# Copyright (c) 2025 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.


import logging
import math
import time
from contextlib import contextmanager
from typing import Any, Dict, List

import numpy as np
import psutil
import SoapySDR
from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX

from common.errors import format_device_error
from common.iqsamples import require_complex64
from hardware.receiver import read_soapy_receiver
from hardware.soapybandwidth import apply_bandwidth, read_bandwidth
from workers.configuration import ConfigurationInbox, report_configuration_failure

# Configure logging for the worker process
logger = logging.getLogger("soapysdr-local")


def _normalize_setting_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _get_bias_setting_keys(sdr: SoapySDR.Device) -> List[str]:
    keys: List[str] = []
    if not hasattr(sdr, "getSettingInfo"):
        return keys
    try:
        for setting in sdr.getSettingInfo():
            key_text = f"{setting.key} {getattr(setting, 'name', '')} {getattr(setting, 'description', '')}"
            if "bias" in key_text.lower():
                keys.append(setting.key)
    except Exception as e:
        logger.warning(f"Failed to enumerate bias settings: {e}")
    return keys


def _apply_soapy_settings(
    sdr: SoapySDR.Device,
    channel: int,
    sdr_settings: Dict[str, Any],
    bias_t: Any,
    bias_setting_keys: List[str],
    soapy_agc: bool,
) -> None:
    if not isinstance(sdr_settings, dict):
        sdr_settings = {}

    # Bias-T via settings
    if bias_t is not None and bias_setting_keys:
        try:
            value = _normalize_setting_value(bool(bias_t))
            for key in bias_setting_keys:
                sdr.writeSetting(key, value)
            logger.info(f"Updated Bias-T via Soapy settings: {value}")
        except Exception as e:
            logger.warning(f"Failed to update Bias-T via Soapy settings: {e}")

    # Bit packing via settings
    if "bitpack" in sdr_settings and sdr_settings["bitpack"] is not None:
        try:
            value = _normalize_setting_value(bool(sdr_settings["bitpack"]))
            sdr.writeSetting("bitpack", value)
            logger.info(f"Updated Soapy setting bitpack: {value}")
        except Exception as e:
            logger.warning(f"Failed to update Soapy setting bitpack: {e}")

    # Clock and time sources
    clock_source = sdr_settings.get("clockSource")
    if clock_source:
        try:
            sdr.setClockSource(clock_source)
            logger.info(f"Updated clock source: {clock_source}")
        except Exception as e:
            logger.warning(f"Failed to update clock source: {e}")

    time_source = sdr_settings.get("timeSource")
    if time_source:
        try:
            sdr.setTimeSource(time_source)
            logger.info(f"Updated time source: {time_source}")
        except Exception as e:
            logger.warning(f"Failed to update time source: {e}")

    # Per-element gains (RX only)
    gains = sdr_settings.get("gains")
    if isinstance(gains, dict) and not soapy_agc:
        for name, value in gains.items():
            if value is None:
                continue
            try:
                sdr.setGain(SOAPY_SDR_RX, channel, name, float(value))
                logger.info(f"Updated gain element {name}: {value} dB")
            except Exception as e:
                logger.debug(f"Failed to update gain element {name}: {e}")


# A readback further than this from the request means the device did not take the tune.
TUNE_TOLERANCE_HZ = 100e3


class TuningRecoveryError(RuntimeError):
    """The previous tuning could not be verified; streaming must stop."""


def tune_receiver(sdr, channel: int, frequency: float) -> float:
    """Tune the RX channel and return the frequency the device reports.

    Several drivers neither raise nor tune when asked for a frequency they cannot reach,
    so the request is checked against the device's range and against the readback.
    """
    try:
        ranges = sdr.getFrequencyRange(SOAPY_SDR_RX, channel)
        highest = max((tuning_range.maximum() for tuning_range in ranges), default=None)
    except Exception as e:
        # No usable range: rely on the readback alone.
        logger.debug(f"Could not read the frequency range: {e}")
        highest = None

    # Only the upper limit is enforced: some drivers tune below the minimum they report
    # (direct sampling, for example).
    if (
        not math.isfinite(frequency)
        or frequency < 0
        or (highest is not None and frequency > highest)
    ):
        limit = "" if highest is None else f" (0 to {highest / 1e6:g} MHz)"
        raise ValueError(
            f"Frequency {frequency / 1e6:g} MHz is outside the device's tuning range{limit}"
        )

    sdr.setFrequency(SOAPY_SDR_RX, channel, frequency)
    actual = float(sdr.getFrequency(SOAPY_SDR_RX, channel))
    if not math.isfinite(actual) or abs(actual - frequency) > TUNE_TOLERANCE_HZ:
        raise ValueError(
            f"Device reports {actual / 1e6:g} MHz after a request for {frequency / 1e6:g} MHz"
        )
    return actual


def soapysdr_local_worker_process(
    config_queue, data_queue, stop_event, iq_queue_fft=None, iq_queue_demod=None
):
    """
    Worker process for SoapySDR operations.

    This function runs in a separate process to handle local SoapySDR devices.
    It receives configuration through a queue, streams IQ data to separate queues,
    and sends status/error messages through data_queue.

    Args:
        config_queue: Queue for receiving configuration from the main process
        data_queue: Queue for sending processed data back to the main process
        stop_event: Event to signal the process to stop
        iq_queue_fft: Queue for streaming raw IQ samples to FFT processor
        iq_queue_demod: Queue for streaming raw IQ samples to demodulators
    """

    # Default configuration
    sdr = None
    sdr_id = None
    client_id = None
    rx_stream = None
    config = {}
    stage = "reading initial configuration"

    logger.info(f"SoapySDR worker process started for SDR {sdr_id} for client {client_id}")

    try:
        # Wait for initial configuration
        logger.info(f"Waiting for initial configuration for SDR {sdr_id} for client {client_id}...")
        config = config_queue.get()

        logger.info(f"Initial configuration: {config}")
        new_config = config
        old_config = config

        # Configure the SoapySDR device
        sdr_id = config.get("sdr_id")
        client_id = config.get("client_id")
        fft_size = config.get("fft_size", 16384)
        fft_window = config.get("fft_window", "hanning")

        # FFT averaging configuration (passed to IQ consumers)
        fft_averaging = config.get("fft_averaging", 6)

        # FFT overlap (passed to IQ consumers)
        fft_overlap_percent = int(config.get("fft_overlap_percent", 0) or 0)
        fft_overlap_depth = int(config.get("fft_overlap_depth", 16) or 16)

        # Track whether we have IQ consumers
        has_iq_consumers = iq_queue_fft is not None or iq_queue_demod is not None

        driver = config.get("driver", "")
        serial_number = config.get("serial_number", "")

        # Local device - use driver and serial directly
        device_args = f"driver={driver}"
        if serial_number:
            device_args += f",serial={serial_number}"

        logger.info(f"Connecting to SoapySDR device with args: {device_args}")

        # Create the device instance
        bias_setting_keys: List[str] = []
        stage = "opening device"
        try:
            # Attempt to connect to the specified device
            sdr = SoapySDR.Device(device_args)
            stage = "reading device capabilities"

            # Get device info
            device_driver = sdr.getDriverKey()
            hardware = sdr.getHardwareKey()
            logger.info(f"Connected to {device_driver} ({hardware})")

            bias_setting_keys = _get_bias_setting_keys(sdr)

            # Query supported sample rates
            channel = config.get("channel", 0)
            supported_rates = get_supported_sample_rates(sdr, channel)
            logger.debug(f"Supported sample rate ranges: {supported_rates}")

            # Add some extra sample rates to the list
            extra_sample_rates: List[float] = []
            usable_rates = []

            for rate in extra_sample_rates:
                for rate_range in supported_rates:
                    if "minimum" in rate_range and "maximum" in rate_range:
                        if rate_range["minimum"] <= rate <= rate_range["maximum"]:
                            usable_rates.append(rate)
                            break

            logger.debug(f"Usable sample rates: {[rate / 1e6 for rate in usable_rates]} MHz")

            # Now choose a sample rate that is supported
            sample_rate = config.get("sample_rate", 2.048e6)
            if usable_rates and sample_rate not in usable_rates:
                # Find the closest supported rate
                closest_rate = min(usable_rates, key=lambda x: abs(x - sample_rate))
                logger.info(
                    f"Requested sample rate {sample_rate / 1e6} MHz is not supported. Using closest rate: {closest_rate / 1e6} MHz"
                )
                sample_rate = closest_rate

            # Set sample rate
            sdr.setSampleRate(SOAPY_SDR_RX, channel, sample_rate)
            actual_sample_rate = sdr.getSampleRate(SOAPY_SDR_RX, channel)
            logger.debug(f"Sample rate set to {actual_sample_rate / 1e6} MHz")

            # Number of samples required for each iteration
            num_samples = calculate_samples_per_scan(actual_sample_rate, fft_size)

        except Exception:
            # The outer handler adds the attempted device and native error to the queue message.
            raise

        # Configure the device
        stage = "configuring receiver"
        center_freq = config.get("center_freq", 100e6)
        # Frequency contract:
        # - logical_center_freq: user-facing "true RF" center for pipeline consumers
        # - actual_freq: device-reported RF tune center (after offset compensation)
        logical_center_freq = center_freq
        sample_rate = config.get("sample_rate", 2.048e6)
        gain = config.get("gain", 25.4)
        antenna = config.get("antenna", "")
        channel = config.get("channel", 0)
        offset_freq = int(config.get("offset_freq", 0))
        ppm_error = float(config.get("ppm_error", 0) or 0)
        bias_t = config.get("bias_t", None)
        sdr_settings = config.get("sdr_settings", {})

        # Set sample rate
        sdr.setSampleRate(SOAPY_SDR_RX, channel, sample_rate)
        actual_sample_rate = sdr.getSampleRate(SOAPY_SDR_RX, channel)
        # Rate changes are detected against the requested rate: the rate a device
        # reports can differ slightly from the request, which would make every
        # configuration update look like a rate change.
        requested_sample_rate = sample_rate
        logger.info(f"Sample rate set to {actual_sample_rate / 1e6} MHz")

        # Set center frequency
        actual_freq = tune_receiver(sdr, channel, center_freq + offset_freq)
        logger.info(
            f"Center frequency set: logical={logical_center_freq / 1e6} MHz, rf={actual_freq / 1e6} MHz"
        )

        # Apply ppm correction if supported
        if ppm_error:
            try:
                sdr.setFrequencyCorrection(SOAPY_SDR_RX, channel, ppm_error)
                logger.info(f"Applied frequency correction: {ppm_error} ppm")
            except Exception as e:
                logger.warning(f"Failed to apply frequency correction: {e}")

        # Set gain
        if config.get("soapy_agc", False):
            sdr.setGainMode(SOAPY_SDR_RX, channel, True)
            logger.info("Automatic gain control enabled")

        else:
            sdr.setGainMode(SOAPY_SDR_RX, channel, False)
            sdr.setGain(SOAPY_SDR_RX, channel, gain)
            actual_gain = sdr.getGain(SOAPY_SDR_RX, channel)
            logger.info(f"Gain set to {actual_gain} dB")

        # Set antenna if specified
        if antenna:
            sdr.setAntenna(SOAPY_SDR_RX, channel, antenna)
            selected_antenna = sdr.getAntenna(SOAPY_SDR_RX, channel)
            logger.info(f"Antenna set to {selected_antenna}")

        _apply_soapy_settings(
            sdr,
            channel,
            sdr_settings,
            bias_t,
            bias_setting_keys,
            config.get("soapy_agc", False),
        )

        # Readback is sent independently from requested settings so the UI can
        # show driver rounding, mode restrictions, and configuration failures.
        default_bandwidth = read_bandwidth(sdr, SOAPY_SDR_RX, channel)

        def report_receiver():
            data_queue.put(
                {
                    "type": "receiver",
                    "sdr_id": sdr_id,
                    "status": read_soapy_receiver(sdr, SOAPY_SDR_RX, channel, logger),
                }
            )

        def update_bandwidth(selection):
            status = apply_bandwidth(
                sdr,
                SOAPY_SDR_RX,
                channel,
                actual_sample_rate,
                selection,
                driver,
                logger,
                default_bandwidth=default_bandwidth,
            )
            data_queue.put({"type": "bandwidth", "sdr_id": sdr_id, "status": status})

        bandwidth_selection = (sdr_settings if isinstance(sdr_settings, dict) else {}).get(
            "bandwidth"
        )
        update_bandwidth(bandwidth_selection)
        report_receiver()

        def restore_bandwidth(selection):
            """Apply the selected policy, including clearing a previous override."""
            nonlocal bandwidth_selection
            requested = selection
            if requested is None and bandwidth_selection is not None:
                requested = "driver"
            update_bandwidth(requested)
            bandwidth_selection = selection

        # Enable DC offset correction for devices that support it (e.g., USRP B200/B210)
        try:
            if sdr.hasDCOffsetMode(SOAPY_SDR_RX, channel):
                sdr.setDCOffsetMode(SOAPY_SDR_RX, channel, True)
                logger.info("Enabled automatic DC offset correction")
        except Exception as e:
            logger.debug(f"DC offset correction not available or failed: {e}")

        def open_stream():
            # Read from the configured channel; the default would always be channel 0.
            stream = sdr.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32, [channel])
            try:
                # Activation reports a failure as a return code, not as an exception;
                # ignoring it left the worker reading a stream that never started.
                code = sdr.activateStream(stream)
                if isinstance(code, int) and code != 0:
                    raise RuntimeError(
                        f"activateStream failed: {SoapySDR.errToStr(code)} (code {code})"
                    )
            except Exception:
                # The handle was allocated; without this it would leak on every retry.
                try:
                    sdr.closeStream(stream)
                except Exception as close_error:
                    logger.debug(f"Could not close the stream that failed to start: {close_error}")
                raise
            return stream

        def retune_receiver(next_channel, next_frequency):
            """Reject a tune only after the previous channel is safe to resume."""
            nonlocal actual_freq
            try:
                return tune_receiver(sdr, next_channel, next_frequency)
            except Exception as tune_error:
                try:
                    # Range checks and ignored setters may leave RX untouched. Check
                    # the active channel first, including after a failed channel switch.
                    try:
                        unchanged = float(sdr.getFrequency(SOAPY_SDR_RX, channel)) == actual_freq
                    except Exception:
                        unchanged = False
                    if not unchanged:
                        # A setter can clamp or even raise after changing the hardware.
                        # Keep the verified readback for the resumed chunks' RF labels.
                        actual_freq = tune_receiver(sdr, channel, actual_freq)
                except Exception as restore_error:
                    raise TuningRecoveryError(
                        f"Tune failed ({tune_error}); could not restore the previous tuning: "
                        f"{restore_error}"
                    ) from restore_error
                raise

        @contextmanager
        def reopened_stream():
            """Flush RX around a device change and reopen only with verified tuning.

            Reopening must not depend on the change succeeding: a setter that
            raised used to leave the worker reading from the closed stream. An
            unrecoverable tuning failure instead exits through worker cleanup.
            """
            nonlocal rx_stream
            closing, rx_stream = rx_stream, None
            # A previous reopen can still be failing when the next retune arrives.
            if closing is not None:
                try:
                    sdr.deactivateStream(closing)
                finally:
                    sdr.closeStream(closing)
            can_reopen = True
            try:
                yield
            except TuningRecoveryError:
                # The outer error/termination path must run without starting RX again.
                can_reopen = False
                raise
            finally:
                if can_reopen:
                    rx_stream = open_stream()

        # Set up the streaming
        stage = "setting up RX stream"
        rx_stream = open_stream()
        logger.debug("SoapySDR stream activated")

        # if we reached here, we can set the UI to streaming
        data_queue.put(
            {
                "type": "streamingstart",
                "client_id": client_id,
                "message": None,
                "timestamp": time.time(),
            }
        )
        stage = "streaming samples"

        # Performance monitoring stats
        stats: Dict[str, Any] = {
            "samples_read": 0,
            "iq_chunks_out": 0,
            "read_errors": 0,
            "queue_drops": 0,
            "last_activity": None,
            "errors": 0,
            "cpu_percent": 0.0,
            "memory_mb": 0.0,
            "memory_percent": 0.0,
        }
        last_stats_send = time.time()
        stats_send_interval = 1.0
        stream_chunk_id = 0
        stream_sample_index = 0

        # CPU and memory monitoring
        process = psutil.Process()
        last_cpu_check = time.time()
        cpu_check_interval = 0.5

        inbox = ConfigurationInbox(config_queue)

        # Main processing loop
        while not stop_event.is_set():
            # Update CPU and memory usage periodically
            current_time = time.time()
            if current_time - last_cpu_check >= cpu_check_interval:
                try:
                    cpu_percent = process.cpu_percent()
                    mem_info = process.memory_info()
                    memory_mb = mem_info.rss / (1024 * 1024)
                    memory_percent = process.memory_percent()
                    stats["cpu_percent"] = cpu_percent
                    stats["memory_mb"] = memory_mb
                    stats["memory_percent"] = memory_percent
                    last_cpu_check = current_time
                except Exception as e:
                    logger.debug(f"Error updating CPU/memory usage: {e}")

            # Send stats periodically via data_queue
            if current_time - last_stats_send >= stats_send_interval:
                data_queue.put(
                    {
                        "type": "stats",
                        "client_id": client_id,
                        "sdr_id": sdr_id,
                        "stats": stats.copy(),
                        "timestamp": current_time,
                    }
                )
                last_stats_send = current_time
            # Check for new configuration without blocking
            new_config = old_config
            try:
                update = inbox.get()
                if update is not None and update.get("type") == "get_center_freq":
                    update["response_queue"].put({"center_freq": logical_center_freq})
                    update = None
                if update is not None:
                    new_config = {**old_config, **update}
                    # old_config follows each accepted change below, so the status
                    # check after them compares against this copy of what was in
                    # force before the update.
                    previous_config = old_config
                    # Partial updates must not discard the chosen filter mode.
                    next_bandwidth = bandwidth_selection
                    if "sdr_settings" in new_config:
                        next_bandwidth = (new_config["sdr_settings"] or {}).get("bandwidth")
                    requested_channel = new_config.get("channel", channel)
                    channel_changed = requested_channel != channel
                    antenna_changed = old_config.get("antenna") != new_config.get(
                        "antenna", old_config.get("antenna")
                    )
                    bandwidth_changed = antenna_changed or bandwidth_selection != next_bandwidth

                    if channel_changed:
                        # Settings belong to individual hardware channels. Configure
                        # the destination while stopped, even when values are unchanged.
                        with reopened_stream():
                            next_rate = new_config.get("sample_rate", actual_sample_rate)
                            next_center = new_config.get("center_freq", center_freq)
                            next_offset = int(new_config.get("offset_freq", offset_freq))
                            next_gain = new_config.get("gain", gain)
                            next_antenna = new_config.get("antenna", antenna)
                            next_ppm = float(new_config.get("ppm_error", ppm_error) or 0)
                            next_agc = new_config.get("soapy_agc", False)
                            sdr.setSampleRate(SOAPY_SDR_RX, requested_channel, next_rate)
                            measured_rate = sdr.getSampleRate(SOAPY_SDR_RX, requested_channel)
                            measured_freq = retune_receiver(
                                requested_channel, next_center + next_offset
                            )
                            sdr.setGainMode(SOAPY_SDR_RX, requested_channel, next_agc)
                            if not next_agc:
                                sdr.setGain(SOAPY_SDR_RX, requested_channel, next_gain)
                            if next_antenna:
                                sdr.setAntenna(SOAPY_SDR_RX, requested_channel, next_antenna)
                            try:
                                sdr.setFrequencyCorrection(
                                    SOAPY_SDR_RX, requested_channel, next_ppm
                                )
                            except Exception as e:
                                logger.warning(f"Failed to apply frequency correction: {e}")
                            _apply_soapy_settings(
                                sdr,
                                requested_channel,
                                new_config.get("sdr_settings", {}),
                                new_config.get("bias_t", None),
                                bias_setting_keys,
                                next_agc,
                            )
                            try:
                                if sdr.hasDCOffsetMode(SOAPY_SDR_RX, requested_channel):
                                    sdr.setDCOffsetMode(SOAPY_SDR_RX, requested_channel, True)
                            except Exception as e:
                                logger.debug(f"DC offset correction unavailable: {e}")

                            # Until the required setters succeed, reopening still uses
                            # the previous channel and its metadata. Once accepted,
                            # retain the new state even if stream setup itself fails.
                            channel = requested_channel
                            actual_sample_rate = measured_rate
                            center_freq = logical_center_freq = next_center
                            offset_freq, actual_freq = next_offset, measured_freq
                            gain, antenna, ppm_error = next_gain, next_antenna, next_ppm
                            num_samples = calculate_samples_per_scan(actual_sample_rate, fft_size)
                            requested_sample_rate = next_rate
                            default_bandwidth = read_bandwidth(sdr, SOAPY_SDR_RX, channel)
                            old_config = {
                                **old_config,
                                **{
                                    key: new_config[key]
                                    for key in (
                                        "channel",
                                        "sample_rate",
                                        "center_freq",
                                        "offset_freq",
                                        "gain",
                                        "antenna",
                                        "ppm_error",
                                        "soapy_agc",
                                        "sdr_settings",
                                        "bias_t",
                                    )
                                    if key in new_config
                                },
                            }
                            restore_bandwidth(next_bandwidth)
                        bandwidth_changed = False

                    if not channel_changed and "sample_rate" in new_config:
                        if requested_sample_rate != new_config["sample_rate"]:
                            # The stream is closed while the sample rate changes.
                            with reopened_stream():
                                sdr.setSampleRate(SOAPY_SDR_RX, channel, new_config["sample_rate"])
                                # Tracked before the stream reopens: if that fails, a
                                # later unrelated update must not set the old rate again.
                                old_config = {
                                    **old_config,
                                    "sample_rate": new_config["sample_rate"],
                                }
                                actual_sample_rate = sdr.getSampleRate(SOAPY_SDR_RX, channel)
                                # Sized before the stream reopens: if that fails, the
                                # chunks read after the recovery still use the new rate.
                                num_samples = calculate_samples_per_scan(
                                    actual_sample_rate, fft_size
                                )
                                # Failed readback or sizing must remain retryable. Commit
                                # before reopening, which may fail after setup succeeded.
                                requested_sample_rate = new_config["sample_rate"]
                                if driver.lower() == "sdrplay":
                                    # This driver resets its filter when the rate changes.
                                    default_bandwidth = read_bandwidth(sdr, SOAPY_SDR_RX, channel)
                                # Restore the filter before reopening: setup/activation
                                # may fail after the new rate has already been accepted.
                                restore_bandwidth(next_bandwidth)
                                # An antenna change below may need another application.
                                bandwidth_changed = antenna_changed

                            logger.info(f"Updated sample rate: {actual_sample_rate}")

                    next_center = new_config.get("center_freq", center_freq)
                    next_offset = int(new_config.get("offset_freq", offset_freq))
                    if next_center != center_freq or next_offset != offset_freq:
                        # Center and offset form one RF target: validating an intermediate
                        # combination can reject a valid converter-frequency change.
                        with reopened_stream():
                            actual_freq = retune_receiver(channel, next_center + next_offset)
                            # Commit together before reopening. A failed reopen must not
                            # undo a tune the device has already accepted.
                            center_freq = logical_center_freq = next_center
                            offset_freq = next_offset
                            old_config = {
                                **old_config,
                                "center_freq": next_center,
                                "offset_freq": next_offset,
                            }

                        logger.info(
                            f"Updated frequency: logical={logical_center_freq}, "
                            f"offset={offset_freq}, rf={actual_freq}"
                        )

                    if "fft_size" in new_config:
                        if old_config.get("fft_size", 0) != new_config["fft_size"]:
                            fft_size = new_config["fft_size"]
                            # Update num_samples when FFT size changes
                            num_samples = calculate_samples_per_scan(actual_sample_rate, fft_size)
                            logger.info(f"Updated FFT size: {fft_size}, num_samples: {num_samples}")

                    if "fft_window" in new_config:
                        if old_config.get("fft_window", None) != new_config["fft_window"]:
                            fft_window = new_config["fft_window"]
                            logger.info(f"Updated FFT window: {fft_window}")

                    if "fft_averaging" in new_config:
                        if old_config.get("fft_averaging", 4) != new_config["fft_averaging"]:
                            fft_averaging = new_config["fft_averaging"]
                            # FFT averaging is now handled by FFT processor
                            logger.info(f"Updated FFT averaging: {fft_averaging}")

                    if "fft_overlap_percent" in new_config:
                        if (
                            old_config.get("fft_overlap_percent", fft_overlap_percent)
                            != new_config["fft_overlap_percent"]
                        ):
                            fft_overlap_percent = int(new_config["fft_overlap_percent"] or 0)
                            logger.info(f"Updated FFT overlap percent: {fft_overlap_percent}%")

                    if "fft_overlap_depth" in new_config:
                        if (
                            old_config.get("fft_overlap_depth", fft_overlap_depth)
                            != new_config["fft_overlap_depth"]
                        ):
                            fft_overlap_depth = int(new_config["fft_overlap_depth"] or 16)
                            logger.info(f"Updated FFT overlap depth: {fft_overlap_depth}")

                    if "soapy_agc" in new_config:
                        if old_config.get("soapy_agc", False) != new_config["soapy_agc"]:
                            if new_config["soapy_agc"]:
                                sdr.setGainMode(SOAPY_SDR_RX, channel, True)
                                logger.info("Enabled automatic gain control")
                            else:
                                sdr.setGainMode(SOAPY_SDR_RX, channel, False)
                                if "gain" in new_config:
                                    sdr.setGain(SOAPY_SDR_RX, channel, new_config["gain"])
                                    logger.info(f"Set manual gain to {new_config['gain']} dB")

                    if "gain" in new_config and new_config.get("soapy_agc", False) is False:
                        if old_config.get("gain", 0) != new_config["gain"]:
                            sdr.setGain(SOAPY_SDR_RX, channel, new_config["gain"])
                            actual_gain = sdr.getGain(SOAPY_SDR_RX, channel)
                            logger.info(f"Updated gain: {actual_gain} dB")

                    if "antenna" in new_config:
                        if old_config.get("antenna", "") != new_config["antenna"]:
                            sdr.setAntenna(SOAPY_SDR_RX, channel, new_config["antenna"])
                            selected_antenna = sdr.getAntenna(SOAPY_SDR_RX, channel)
                            logger.info(f"Updated antenna: {selected_antenna}")

                    if "ppm_error" in new_config:
                        if old_config.get("ppm_error", 0) != new_config["ppm_error"]:
                            try:
                                ppm_error = float(new_config["ppm_error"] or 0)
                                sdr.setFrequencyCorrection(SOAPY_SDR_RX, channel, ppm_error)
                                logger.info(f"Updated frequency correction: {ppm_error} ppm")
                            except Exception as e:
                                logger.warning(f"Failed to update frequency correction: {e}")

                    if "bias_t" in new_config or "sdr_settings" in new_config:
                        if old_config.get("bias_t") != new_config.get("bias_t") or old_config.get(
                            "sdr_settings"
                        ) != new_config.get("sdr_settings"):
                            _apply_soapy_settings(
                                sdr,
                                channel,
                                new_config.get("sdr_settings", {}),
                                new_config.get("bias_t", None),
                                bias_setting_keys,
                                new_config.get("soapy_agc", False),
                            )

                    if bandwidth_changed:
                        # Rate/channel changes restore their filters while stopped;
                        # antenna and filter-mode changes can still need work here.
                        restore_bandwidth(next_bandwidth)

                    if any(
                        previous_config.get(key) != new_config.get(key)
                        for key in (
                            "gain",
                            "sample_rate",
                            "center_freq",
                            "offset_freq",
                            "ppm_error",
                            "antenna",
                            "soapy_agc",
                            "sdr_settings",
                            "channel",
                        )
                    ):
                        report_receiver()
                    old_config = new_config
                    # Acceptance is broadcast by the parent; this acknowledges
                    # hardware completion so decoders restart against settled IQ.
                    data_queue.put(
                        {
                            "type": "config-applied",
                            "config_revision": new_config.get("config_revision", 0),
                        }
                    )

            except TuningRecoveryError:
                # Do not let the normal retry path reopen RX with unverified labels.
                raise
            except Exception as e:
                error_msg = f"Error processing configuration: {str(e)}"
                logger.error(error_msg)
                logger.exception(e)

                # A failed tune must reconcile the UI with measured hardware,
                # but only if this request is still the latest one in the parent.
                report_configuration_failure(
                    data_queue,
                    new_config,
                    read_soapy_receiver(sdr, SOAPY_SDR_RX, channel, logger),
                    error_msg,
                    offset=offset_freq,
                    applied_config={
                        "center_freq": logical_center_freq,
                        "offset_freq": offset_freq,
                        "channel": channel,
                    },
                )

            try:
                if rx_stream is None:
                    # Reopening failed after a device change; try again before reading.
                    rx_stream = open_stream()

                # Create a buffer for the samples - read directly the number of samples we need
                samples_buffer = np.zeros(num_samples, dtype=np.complex64)

                # Track how many samples we've accumulated so far
                buffer_position = 0
                max_attempts = 10  # Consecutive failed reads before abandoning this frame
                attempts = 0

                # Continue reading until we have enough samples or exceed max attempts
                while (
                    buffer_position < num_samples
                    and attempts < max_attempts
                    and not stop_event.is_set()
                ):
                    # Calculate how many more samples we need
                    samples_remaining = num_samples - buffer_position

                    # Read samples into the appropriate part of our buffer
                    # Pass the appropriate view of the buffer starting at current position
                    buffer_view = samples_buffer[buffer_position:]
                    sr = sdr.readStream(
                        rx_stream, [buffer_view], samples_remaining, timeoutUs=1000000
                    )
                    if sr.ret < 0:
                        stats["last_read_error"] = (
                            f"SoapySDR readStream: {SoapySDR.errToStr(sr.ret)} (code {sr.ret})"
                        )

                    if sr.ret > 0:
                        stats.pop("last_read_error", None)
                        # We got samples - add to our position
                        samples_read = sr.ret
                        buffer_position += samples_read
                        stats["samples_read"] += samples_read
                        stats["last_activity"] = time.time()
                        # Only consecutive failures count towards giving up.
                        attempts = 0
                        logger.debug(
                            f"Read {samples_read} samples, accumulated {buffer_position}/{num_samples}"
                        )

                    elif sr.ret == -4:  # SOAPY_SDR_OVERFLOW
                        stats["read_errors"] += 1
                        # Overflow error - the internal ring buffer filled up because we didn't read fast enough
                        logger.warning(
                            "Buffer overflow detected (SOAPY_SDR_OVERFLOW), samples may have been lost"
                        )

                    elif sr.ret == -1:  # SOAPY_SDR_TIMEOUT
                        stats["read_errors"] += 1
                        logger.warning("Stream timeout detected (SOAPY_SDR_TIMEOUT)")

                    elif sr.ret == -2:  # SOAPY_SDR_STREAM_ERROR
                        stats["read_errors"] += 1
                        logger.warning("Stream error detected (SOAPY_SDR_STREAM_ERROR)")

                    elif sr.ret == -3:  # SOAPY_SDR_CORRUPTION
                        stats["read_errors"] += 1
                        logger.warning("Data corruption detected (SOAPY_SDR_CORRUPTION)")

                    elif sr.ret == -5:  # SOAPY_SDR_NOT_SUPPORTED
                        stats["read_errors"] += 1
                        logger.warning("Operation not supported (SOAPY_SDR_NOT_SUPPORTED)")

                    elif sr.ret == -6:  # SOAPY_SDR_TIME_ERROR
                        stats["read_errors"] += 1
                        logger.warning("Timestamp error detected (SOAPY_SDR_TIME_ERROR)")

                    elif sr.ret == -7:  # SOAPY_SDR_UNDERFLOW
                        stats["read_errors"] += 1
                        logger.warning("Buffer underflow detected (SOAPY_SDR_UNDERFLOW)")

                    else:
                        stats["read_errors"] += 1
                        logger.warning(f"readStream returned unknown error code {sr.ret}")
                        time.sleep(0.1)

                    if sr.ret <= 0:
                        # Count every failed read, not only unknown codes. A dead
                        # device otherwise keeps this loop busy forever, and the
                        # outer loop never sends stats or applies configuration.
                        attempts += 1

                    # Check if we have enough samples for processing
                if buffer_position < num_samples:
                    logger.warning(
                        f"Could not get enough samples after {attempts} attempts: {buffer_position}/{num_samples}"
                    )
                    time.sleep(0.1)
                    continue

                # We have enough samples to process - no need to slice since we filled the buffer exactly
                samples = samples_buffer

                # Enforce pipeline contract: workers publish complex64 IQ samples.
                samples = require_complex64(samples, source="soapysdr-local-worker")

                # Remove DC offset spike
                samples = remove_dc_offset(samples)
                chunk_sample_count = len(samples)
                chunk_id = stream_chunk_id
                chunk_start_sample = stream_sample_index
                stream_chunk_id += 1
                stream_sample_index += chunk_sample_count

                # Stream IQ data to consumers (FFT processor, demodulators, etc.)
                # Broadcast to both queues so FFT and demodulation can work independently
                if has_iq_consumers:
                    try:
                        # Prepare IQ message with metadata
                        timestamp = time.time()

                        # Broadcast to FFT queue (for waterfall display)
                        if iq_queue_fft is not None:
                            try:
                                if not iq_queue_fft.full():
                                    iq_message = {
                                        "samples": samples.copy(),
                                        # `center_freq` must stay logical so demod/decoder math
                                        # remains stable and independent of hardware tune offsets.
                                        "center_freq": logical_center_freq,
                                        "logical_center_freq_hz": logical_center_freq,
                                        "rf_center_freq_hz": actual_freq,
                                        "dsp_shift_hz": 0.0,
                                        "offset_freq_hz": offset_freq,
                                        "sample_rate": actual_sample_rate,
                                        "timestamp": timestamp,
                                        "stream_chunk_id": chunk_id,
                                        "stream_start_sample": chunk_start_sample,
                                        "stream_sample_count": chunk_sample_count,
                                        "config": {
                                            "fft_size": fft_size,
                                            "fft_window": fft_window,
                                            "fft_averaging": fft_averaging,
                                            "fft_overlap_percent": fft_overlap_percent,
                                            "fft_overlap_depth": fft_overlap_depth,
                                        },
                                    }
                                    iq_queue_fft.put_nowait(iq_message)
                                    stats["iq_chunks_out"] += 1
                                else:
                                    stats["queue_drops"] += 1
                            except Exception:
                                stats["queue_drops"] += 1

                        # Broadcast to demodulation queue
                        if iq_queue_demod is not None:
                            try:
                                if not iq_queue_demod.full():
                                    # Make a copy for demod queue
                                    demod_message = {
                                        "samples": samples.copy(),
                                        "center_freq": logical_center_freq,
                                        "logical_center_freq_hz": logical_center_freq,
                                        "rf_center_freq_hz": actual_freq,
                                        "dsp_shift_hz": 0.0,
                                        "offset_freq_hz": offset_freq,
                                        "sample_rate": actual_sample_rate,
                                        "timestamp": timestamp,
                                        "stream_chunk_id": chunk_id,
                                        "stream_start_sample": chunk_start_sample,
                                        "stream_sample_count": chunk_sample_count,
                                    }
                                    iq_queue_demod.put_nowait(demod_message)
                                    stats["iq_chunks_out"] += 1
                                else:
                                    stats["queue_drops"] += 1
                            except Exception:
                                stats["queue_drops"] += 1

                    except Exception as e:
                        logger.debug(f"Could not queue IQ data: {str(e)}")

            except Exception as e:
                error_msg = format_device_error(
                    "SoapySDR",
                    "reading samples",
                    e,
                    driver=config.get("driver"),
                    serial=config.get("serial_number"),
                )
                logger.exception(error_msg)
                stats["errors"] += 1

                # Send error back to the main process
                data_queue.put(
                    {
                        "type": "error",
                        "client_id": client_id,
                        "message": error_msg,
                        "timestamp": time.time(),
                    }
                )

                # Pause before retrying
                time.sleep(1)

    except Exception as e:
        error_msg = format_device_error(
            "SoapySDR",
            stage,
            e,
            driver=config.get("driver"),
            serial=config.get("serial_number"),
        )
        logger.exception(error_msg)

        # Send error back to the main process
        data_queue.put(
            {
                "type": "error",
                "client_id": client_id,
                "message": error_msg,
                "timestamp": time.time(),
            }
        )

    finally:
        # Close the stream first: nothing reads it any more, and a device left
        # streaming through the pause below only overflows.
        logger.info(f"Cleaning up resources for SDR {sdr_id}...")
        if rx_stream and sdr:
            try:
                sdr.deactivateStream(rx_stream)
                sdr.closeStream(rx_stream)
                logger.info("SoapySDR stream closed")
            except Exception as e:
                logger.error(f"Error closing SoapySDR stream: {str(e)}")

        # Sleep for 0.5 second to allow the main process to read the data queue messages
        time.sleep(0.5)

        # Send termination signal
        data_queue.put(
            {
                "type": "terminated",
                "client_id": client_id,
                "sdr_id": sdr_id,
                "timestamp": time.time(),
            }
        )

        logger.info("SoapySDR worker process terminated")


# Target blocks per second for constant rate streaming
TARGET_BLOCKS_PER_SEC = 15


def calculate_samples_per_scan(sample_rate, fft_size):
    """Calculate number of samples per scan for constant block rate streaming."""
    if fft_size is None:
        fft_size = 8192

    # Calculate block size for constant rate
    # At 1 MHz: 1,000,000 / 10 = 100,000 samples (100ms per block)
    # At 8 MHz: 8,000,000 / 10 = 800,000 samples (100ms per block)
    num_samples = int(sample_rate / TARGET_BLOCKS_PER_SEC)

    # Round up to next power of 2 for efficient FFT processing
    num_samples = 2 ** int(np.ceil(np.log2(num_samples)))

    # Ensure minimum block size (use fft_size as floor)
    num_samples = max(num_samples, fft_size)

    # Cap at reasonable maximum (1M samples)
    num_samples = min(num_samples, 1048576)

    return num_samples


def remove_dc_offset(samples):
    """
    Remove DC offset by subtracting the mean
    """
    # Calculate the mean of the complex samples
    mean_i = np.mean(np.real(samples))
    mean_q = np.mean(np.imag(samples))

    # Subtract the mean
    samples_no_dc = samples - (mean_i + 1j * mean_q)

    return samples_no_dc


def get_supported_sample_rates(sdr, channel=0):
    """
    Retrieve the supported sample rates from the SoapySDR device.

    Args:
        sdr: SoapySDR device instance
        channel: Channel number (default: 0)

    Returns:
        List of dictionaries with minimum and maximum sample rates for each range
    """
    try:
        sample_rate_ranges = sdr.getSampleRateRange(SOAPY_SDR_RX, channel)
        supported_rates = []

        for rate_range in sample_rate_ranges:
            # Call the methods to get the actual values
            min_val = rate_range.minimum()
            max_val = rate_range.maximum()
            step_val = rate_range.step() if hasattr(rate_range, "step") else 0

            supported_rates.append({"minimum": min_val, "maximum": max_val, "step": step_val})

        return supported_rates
    except Exception as e:
        return [{"error": str(e)}]
