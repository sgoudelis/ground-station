# flake8: noqa
# pylint: skip-file
# mypy: ignore-errors
# Native bindings are untyped; keep exports visible when checking this file directly.

import logging
import time
from contextlib import contextmanager
from typing import Any, Dict

import numpy as np
import psutil

from common.errors import format_device_error
from common.iqsamples import require_complex64
from hardware.receiver import read_uhd_receiver
from hardware.soapybandwidth import apply_bandwidth, read_bandwidth
from hardware.uhdsettings import UhdBandwidth, apply_uhd_sources
from workers.configuration import ConfigurationInbox, report_configuration_failure

# Configure logging for the worker process
logger = logging.getLogger("uhd-worker")

try:
    import uhd
except ImportError:
    uhd = None
    logging.warning("UHD library not found. UHD functionality will not be available.")


def uhd_worker_process(
    config_queue, data_queue, stop_event, iq_queue_fft=None, iq_queue_demod=None
):
    """
    Worker process for UHD operations.

    This function runs in a separate process to avoid segmentation faults.
    It receives configuration through a queue, streams IQ data to separate queues,
    and sends status/error messages through data_queue.

    Args:
        config_queue: Queue for receiving configuration from the main process
        data_queue: Queue for sending processed data back to the main process
        stop_event: Event to signal the process to stop
        iq_queue_fft: Queue for streaming raw IQ samples to FFT processor
        iq_queue_demod: Queue for streaming raw IQ samples to demodulators
    """

    if uhd is None:
        error_msg = "UHD library not available. Cannot start UHD worker."
        logger.error(error_msg)
        data_queue.put(
            {"type": "error", "client_id": None, "message": error_msg, "timestamp": time.time()}
        )
        data_queue.put(
            {
                "type": "terminated",
                "client_id": None,
                "message": error_msg,
                "timestamp": time.time(),
            }
        )

        return

    # Default configuration
    UHD = None
    sdr_id = None
    client_id = None
    streamer = None
    config = {}
    stage = "reading initial configuration"

    logger.info(f"UHD worker process started for SDR {sdr_id} for client {client_id}")

    try:
        # Wait for initial configuration
        logger.info(f"Waiting for initial configuration for SDR {sdr_id} for client {client_id}...")
        config = config_queue.get()
        logger.info(f"Initial configuration: {config}")
        new_config = config
        old_config = config

        # Configure the SDR device
        sdr_id = config.get("sdr_id")
        serial_number = config.get("serial_number")
        client_id = config.get("client_id")
        fft_size = config.get("fft_size", 16384)
        fft_window = config.get("fft_window", "hanning")

        # FFT averaging configuration (passed to IQ consumers)
        fft_averaging = config.get("fft_averaging", 8)

        # FFT overlap (passed to IQ consumers)
        fft_overlap_percent = int(config.get("fft_overlap_percent", 0) or 0)
        fft_overlap_depth = int(config.get("fft_overlap_depth", 16) or 16)

        # Track whether we have IQ consumers
        has_iq_consumers = iq_queue_fft is not None or iq_queue_demod is not None

        # Connect to the UHD device
        logger.info(f"Connecting to UHD device with serial: {serial_number}...")

        # A confusing issue exists when selecting an SDR with serial=XXXXXX, some times it does
        # not work inside docker containers, the method below is a workaround to fix this issue,
        # it will look up all devices, lookup the one we want based on the serial and then use every
        # other attribute to construct the device args string.

        if serial_number:
            logger.info(f"Looking for device with serial: {serial_number}")

            # Discover all USRP devices (no type filter)
            stage = "discovering devices"
            discovered_devices = uhd.find("")
            logger.info(f"Found {len(discovered_devices)} USRP device(s)")

            # Find the device matching the serial
            stage = "selecting device"
            device_args = None
            discovered_serials = []
            for dev in discovered_devices:
                dev_string = dev.to_string()
                logger.info(f"Discovered: {dev_string}")

                # Compare the whole serial so a shorter prefix cannot select another USRP.
                parts = [part.strip() for part in dev_string.split(",")]
                device_serials = [
                    part.split("=", 1)[1] for part in parts if part.startswith("serial=")
                ]
                discovered_serials.extend(device_serials)
                if str(serial_number) in device_serials:
                    # Use the discovery string but remove the serial key to avoid lookup failure
                    # Keep other identifiers like type, name, product, addr (for network devices)
                    filtered_parts = [p for p in parts if not p.startswith("serial=")]
                    device_args = ",".join(filtered_parts)
                    logger.info(f"Matched device, using args: {device_args}")
                    break

            if not device_args:
                available = ", ".join(discovered_serials) if discovered_serials else "none reported"
                raise LookupError(
                    f"No matching USRP among {len(discovered_devices)} discovered device(s); "
                    f"available serials: {available}"
                )
        else:
            device_args = ""
            logger.info(f"No serial specified, will connect to first available device")

        # Create UHD device
        stage = "opening device"
        device_args = with_receive_buffer(device_args)
        UHD = uhd.usrp.MultiUSRP(device_args)

        # Get device info
        device_info = UHD.get_pp_string()
        logger.info(f"Connected to UHD: {device_info}")

        # Configure the device
        stage = "configuring receiver"
        channel = config.get("channel", 0)
        sdr_settings = config.get("sdr_settings") or {}
        source_errors = apply_uhd_sources(UHD, sdr_settings)
        antenna = config.get("antenna", "RX2")

        # Set antenna
        UHD.set_rx_antenna(antenna, channel)

        # Configure basic parameters
        center_freq = config.get("center_freq", 100e6)
        sample_rate = config.get("sample_rate", 2.048e6)
        gain = config.get("gain", 25.0)
        # Add support for offset frequency (downconverter)
        offset_freq = config.get("offset_freq", 0.0)
        ppm_error = float(config.get("ppm_error", 0) or 0)
        corrected_center_freq = center_freq * (1 + ppm_error * 1e-6)
        # Frequency contract:
        # - logical_center_freq: user-facing "true RF" center for pipeline consumers
        # - actual_freq: device-reported RF/LO tune center
        # UHD may also apply DSP shift; downstream must still anchor on logical center.
        logical_center_freq = corrected_center_freq

        def _set_uhd_rx_freq(desired_center_hz: float, offset_hz: float) -> None:
            """
            Tune UHD to hardware RF center with converter offset applied.
            This intentionally avoids DSP recentering to match Soapy/RTL behavior:
            changing offset moves received spectrum unless center/VFO is also adjusted.

            The frequency is read back by the caller: once this returns the device
            has retuned, and that must be tracked even if the readback then fails.
            """
            UHD.set_rx_freq(uhd.types.TuneRequest(desired_center_hz + offset_hz), channel)

        UHD.set_rx_rate(sample_rate, channel)
        # Rate changes are detected against the requested rate: the rate UHD reports
        # can differ slightly from the request, which would make every configuration
        # update look like a rate change.
        requested_rate = sample_rate

        # Apply center/offset tuning
        _set_uhd_rx_freq(corrected_center_freq, offset_freq)
        actual_freq = UHD.get_rx_freq(channel)
        if offset_freq != 0.0:
            logger.info(f"Applied offset frequency: {offset_freq} Hz")

        UHD.set_rx_gain(gain, channel)

        bandwidth_receiver = UhdBandwidth(UHD)
        default_bandwidth = read_bandwidth(bandwidth_receiver, 0, channel)
        bandwidth_selection = (sdr_settings.get("uhd") or {}).get("bandwidth")

        def update_bandwidth(selection):
            status = apply_bandwidth(
                bandwidth_receiver,
                0,
                channel,
                actual_rate,
                selection,
                "uhd",
                logger,
                default_bandwidth,
            )
            data_queue.put({"type": "bandwidth", "sdr_id": sdr_id, "status": status})

        def report_receiver():
            status = read_uhd_receiver(UHD, channel, logger)
            status["configuration_errors"] = source_errors.copy()
            data_queue.put({"type": "receiver", "sdr_id": sdr_id, "status": status})

        # Enable automatic DC offset correction to mitigate center spike
        UHD.set_rx_dc_offset(True, channel)
        logger.info("Enabled automatic DC offset correction")

        # Allow time for the UHD to settle
        time.sleep(0.01)

        # Verify actual settings
        actual_rate = UHD.get_rx_rate(channel)
        actual_freq = UHD.get_rx_freq(channel)
        actual_gain = UHD.get_rx_gain(channel)
        update_bandwidth(bandwidth_selection)
        report_receiver()

        if ppm_error:
            logger.info(f"Applied frequency correction: {ppm_error} ppm")

        logger.info(
            "UHD configured: "
            f"sample_rate={actual_rate}, logical_center_freq={logical_center_freq}, "
            f"rf_center_freq={actual_freq}, gain={actual_gain}, offset_freq={offset_freq}"
        )

        # Setup streaming with smaller buffer sizes to prevent overflow
        stage = "setting up RX stream"
        stream_args = uhd.usrp.StreamArgs("fc32", "sc16")
        stream_args.channels = [channel]
        # Set smaller buffer sizes to reduce latency and prevent overflow
        stream_args.args = uhd.types.DeviceAddr("num_recv_frames=128,recv_frame_size=4096")
        streamer = UHD.get_rx_stream(stream_args)

        # Calculate the number of samples based on sample rate
        num_samples = calculate_samples_per_scan(actual_rate, fft_size)

        # Whether RX is running, and how many restarts in a row have failed.
        stream_state = {"running": False, "restart_failures": 0}

        # Where the next sample is expected on the device clock, in samples, and
        # whether an overflow was reported since the last good read. Together they
        # give the number of samples an overflow dropped.
        device_clock = {"expected": None, "overflowed": False, "check": False}

        def device_sample_position(metadata, rate):
            """Device-clock position of a read's first sample, or None without a timestamp."""
            if not getattr(metadata, "has_time_spec", False):
                return None
            time_spec = metadata.time_spec
            return time_spec.get_full_secs() * rate + time_spec.get_frac_secs() * rate

        def start_stream():
            command = uhd.types.StreamCMD(uhd.types.StreamMode.start_cont)
            command.stream_now = True
            streamer.issue_stream_cmd(command)
            stream_state["running"] = True
            stream_state["restart_failures"] = 0

        def restart_stream():
            """Start RX again; False if the device refused, which the read loop retries."""
            try:
                start_stream()
            except Exception as e:
                stream_state["restart_failures"] += 1
                logger.warning(
                    "Restarting the UHD RX stream failed (attempt %d of %d): %s",
                    stream_state["restart_failures"],
                    MAX_STREAM_RESTART_ATTEMPTS,
                    e,
                )
                return False
            return True

        @contextmanager
        def paused_stream():
            """Stop RX around a device change, to flush buffers, and always resume it.

            The restart must not depend on the change succeeding: a setter that
            raised used to leave the stream stopped, and every read timed out.
            A restart that fails is not raised here, so it cannot hide the
            setter's own error; the read loop sees the stopped stream and retries.
            """
            streamer.issue_stream_cmd(uhd.types.StreamCMD(uhd.types.StreamMode.stop_cont))
            stream_state["running"] = False
            try:
                yield
            finally:
                # A deliberate pause is not an overflow: forget the expected position.
                device_clock["expected"] = None
                device_clock["overflowed"] = False
                restart_stream()

        # Revision of an applied configuration whose acknowledgement is held back
        # until RX is running again.
        unacknowledged_revision = None

        def acknowledge_config(revision):
            nonlocal unacknowledged_revision
            data_queue.put({"type": "config-applied", "config_revision": revision})
            unacknowledged_revision = None

        start_stream()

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
            "overflows": 0,
            "lost_samples": 0,
            "last_activity": None,
            "errors": 0,
            "cpu_percent": 0.0,
            "memory_mb": 0.0,
            "memory_percent": 0.0,
        }
        last_stats_send = time.time()
        stats_send_interval = 1.0
        usb_overflow_reported = False
        stream_chunk_id = 0
        stream_sample_index = 0
        # Overflows are summarised in one log line per interval, not one line each.
        last_overflow_log = time.time()
        overflows_logged = 0
        # Samples lost just before the first sample of the chunk now being read.
        lost_before_chunk = 0
        # An overflow happened before the chunk now being read, whatever its size.
        gap_before_chunk = False

        # CPU and memory monitoring
        process = psutil.Process()
        last_cpu_check = time.time()
        cpu_check_interval = 0.5

        inbox = ConfigurationInbox(config_queue)
        # Finished chunk messages, queued just before the next read starts.
        pending_deliveries = []

        def deliver_pending():
            for target_queue, message in pending_deliveries:
                try:
                    if not target_queue.full():
                        target_queue.put_nowait(message)
                        stats["iq_chunks_out"] += 1
                    else:
                        stats["queue_drops"] += 1
                except Exception:
                    stats["queue_drops"] += 1
            pending_deliveries.clear()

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
                    # old_config follows each accepted tune below, so the checks that
                    # run after the tunes compare against this copy of what was in
                    # force before the update.
                    previous_config = old_config
                    next_settings = new_config.get("sdr_settings") or {}
                    sources_changed = any(
                        (next_settings.get("uhd") or {}).get(key)
                        != (sdr_settings.get("uhd") or {}).get(key)
                        for key in ("clockSource", "timeSource")
                    )
                    next_bandwidth = (next_settings.get("uhd") or {}).get("bandwidth")
                    bandwidth_changed = (
                        sources_changed
                        or any(
                            old_config.get(key) != new_config.get(key)
                            for key in ("sample_rate", "antenna")
                        )
                        or next_bandwidth != bandwidth_selection
                    )

                    if sources_changed:
                        # Reference changes can reset the clock/rate. Pause RX,
                        # restore the requested tuning, then resume the stream.
                        with paused_stream():
                            source_errors = apply_uhd_sources(UHD, next_settings, sdr_settings)
                            UHD.set_rx_rate(new_config["sample_rate"], channel)
                            actual_rate = UHD.get_rx_rate(channel)
                            num_samples = calculate_samples_per_scan(actual_rate, fft_size)
                            # Leave failed readback or sizing retryable here as well.
                            requested_rate = new_config["sample_rate"]
                            _set_uhd_rx_freq(corrected_center_freq, offset_freq)
                            actual_freq = UHD.get_rx_freq(channel)

                    if "sample_rate" in new_config:
                        if requested_rate != new_config["sample_rate"]:
                            # The stream is stopped while the sample rate changes.
                            with paused_stream():
                                UHD.set_rx_rate(new_config["sample_rate"], channel)
                                actual_rate = UHD.get_rx_rate(channel)
                                num_samples = calculate_samples_per_scan(actual_rate, fft_size)
                                # Failed readback or sizing must remain retryable. Commit
                                # before restarting RX, which can fail independently.
                                requested_rate = new_config["sample_rate"]

                            logger.info(f"Updated sample rate: {actual_rate}")

                    if "center_freq" in new_config:
                        if center_freq != new_config["center_freq"]:
                            # The tracked values change only once the device accepted
                            # the tune, so a failed request is retried when sent again.
                            # They change before the readback: if that fails, the device
                            # is on the new frequency all the same.
                            requested_center = new_config["center_freq"]
                            requested_corrected = requested_center * (1 + ppm_error * 1e-6)
                            with paused_stream():
                                _set_uhd_rx_freq(requested_corrected, offset_freq)
                                center_freq = requested_center
                                corrected_center_freq = requested_corrected
                                logical_center_freq = corrected_center_freq
                                old_config = {**old_config, "center_freq": requested_center}
                                actual_freq = UHD.get_rx_freq(channel)

                            logger.info(
                                f"Updated center frequency: logical={logical_center_freq}, rf={actual_freq}"
                            )

                    if "offset_freq" in new_config:
                        if offset_freq != new_config["offset_freq"]:
                            requested_offset = new_config["offset_freq"]
                            with paused_stream():
                                _set_uhd_rx_freq(corrected_center_freq, requested_offset)
                                offset_freq = requested_offset
                                old_config = {**old_config, "offset_freq": requested_offset}
                                actual_freq = UHD.get_rx_freq(channel)
                            if offset_freq != 0.0:
                                logger.info(f"Updated offset frequency: {offset_freq}")
                            else:
                                logger.info("Disabled offset frequency")

                    if "ppm_error" in new_config:
                        new_ppm_error = float(new_config["ppm_error"] or 0)
                        if ppm_error != new_ppm_error:
                            requested_corrected = center_freq * (1 + new_ppm_error * 1e-6)
                            with paused_stream():
                                _set_uhd_rx_freq(requested_corrected, offset_freq)
                                ppm_error = new_ppm_error
                                corrected_center_freq = requested_corrected
                                logical_center_freq = corrected_center_freq
                                old_config = {**old_config, "ppm_error": new_config["ppm_error"]}
                                actual_freq = UHD.get_rx_freq(channel)

                            logger.info(f"Updated frequency correction: {ppm_error} ppm")

                    if "gain" in new_config:
                        if actual_gain != new_config["gain"]:
                            UHD.set_rx_gain(new_config["gain"], channel)
                            actual_gain = UHD.get_rx_gain(channel)
                            logger.info(f"Updated gain: {actual_gain}")

                    if "fft_size" in new_config:
                        if old_config.get("fft_size", 0) != new_config["fft_size"]:
                            fft_size = new_config["fft_size"]

                            # Update num_samples when FFT size changes
                            num_samples = calculate_samples_per_scan(actual_rate, fft_size)

                            # Create receive buffer

                            logger.info(f"Updated FFT size: {fft_size}")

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

                    if "antenna" in new_config:
                        if old_config.get("antenna", None) != new_config["antenna"]:
                            UHD.set_rx_antenna(new_config["antenna"], channel)
                            logger.info(f"Updated antenna: {new_config['antenna']}")

                    if bandwidth_changed:
                        selection = next_bandwidth
                        if selection is None and bandwidth_selection is not None:
                            selection = "driver"
                        update_bandwidth(selection)
                        bandwidth_selection = next_bandwidth
                    if any(
                        previous_config.get(key) != new_config.get(key)
                        for key in (
                            "gain",
                            "sample_rate",
                            "center_freq",
                            "offset_freq",
                            "ppm_error",
                            "antenna",
                            "sdr_settings",
                        )
                    ):
                        report_receiver()
                    sdr_settings = next_settings
                    old_config = new_config
                    # Acceptance is broadcast by the parent; this acknowledges
                    # hardware completion so decoders restart against settled IQ.
                    # With RX still stopped there is no IQ to restart against, so
                    # the acknowledgement waits for the stream to come back.
                    applied_revision = new_config.get("config_revision", 0)
                    if stream_state["running"]:
                        acknowledge_config(applied_revision)
                    else:
                        unacknowledged_revision = applied_revision

            except Exception as e:
                error_msg = f"Error processing configuration: {str(e)}"
                logger.error(error_msg)
                logger.exception(e)

                # A failed tune must reconcile the UI with measured hardware,
                # but only if this request is still the latest one in the parent.
                measured_status = read_uhd_receiver(UHD, channel, logger)
                report_configuration_failure(
                    data_queue,
                    new_config,
                    measured_status,
                    error_msg,
                    offset=offset_freq,
                    correction=1 + ppm_error * 1e-6,
                )
                # Nothing to roll back: center, offset and correction are only
                # updated after the device accepted them. A readback that failed
                # after an accepted tune left the RF label behind, so take it
                # from the measurement just made.
                if measured_status.get("frequency_hz") is not None:
                    actual_freq = measured_status["frequency_hz"]

            if not stream_state["running"]:
                # A restart after a device change failed. Reading a stopped stream
                # only times out, so retry first and give up with a clear error.
                if stream_state["restart_failures"] >= MAX_STREAM_RESTART_ATTEMPTS:
                    restart_msg = (
                        "UHD RX stream could not be restarted after "
                        f"{MAX_STREAM_RESTART_ATTEMPTS} attempts. Streaming has been stopped."
                    )
                    logger.error(restart_msg)
                    data_queue.put(
                        {
                            "type": "error",
                            "client_id": client_id,
                            "message": restart_msg,
                            "timestamp": time.time(),
                        }
                    )
                    stop_event.set()
                    break
                if not restart_stream():
                    time.sleep(0.1)
                    continue
                if unacknowledged_revision is not None:
                    # RX is back: the held configuration is now really in effect.
                    acknowledge_config(unacknowledged_revision)

            try:
                # Receive straight into this chunk's own array. recv() releases the
                # GIL and keeps draining the device until the array is full; short
                # reads left the transport unserviced whenever this thread waited
                # for the GIL, which overflowed it at high sample rates.
                samples_buffer = np.zeros((1, num_samples), dtype=np.complex64)
                buffer_position = 0
                # Set when an overflow ends this chunk early. Every chunk is then
                # continuous: a loss always sits between two chunks, never inside one.
                chunk_cut = False

                # Queue the previous chunk only now, as the last step before recv().
                # The queue feeder threads hold the GIL while they serialize it, so
                # that work must overlap the next read and not delay its start.
                deliver_pending()

                while buffer_position < num_samples and not stop_event.is_set():
                    metadata = uhd.types.RXMetadata()
                    try:
                        num_rx_samples = streamer.recv(
                            samples_buffer[:, buffer_position:], metadata, 0.05
                        )
                    except RuntimeError as e:
                        error_text = str(e)
                        if "LIBUSB_TRANSFER_OVERFLOW" in error_text:
                            if not usb_overflow_reported:
                                usb_overflow_reported = True
                                overflow_msg = (
                                    "USB RX overflow (LIBUSB_TRANSFER_OVERFLOW). "
                                    "Streaming has been stopped."
                                )
                                logger.error(overflow_msg)
                                data_queue.put(
                                    {
                                        "type": "error",
                                        "client_id": client_id,
                                        "message": overflow_msg,
                                        "timestamp": time.time(),
                                    }
                                )
                            stop_event.set()
                            break
                        raise

                    if metadata.error_code != uhd.types.RXMetadataErrorCode.none:
                        stats["read_errors"] += 1
                        stats["last_read_error"] = (
                            f"UHD receiver: {metadata.strerror()} (code {metadata.error_code})"
                        )
                        if metadata.error_code == uhd.types.RXMetadataErrorCode.overflow:
                            stats["overflows"] += 1
                            device_clock["overflowed"] = True
                            if buffer_position > 0:
                                # Deliver what was read before the loss as its own chunk.
                                chunk_cut = True
                                break
                            continue
                        logger.warning(f"Receiver error: {metadata.strerror()}")
                        # What was read before the error is good and goes out as its own
                        # chunk. The device clock shows at the next sample whether any
                        # are missing after it.
                        device_clock["check"] = True
                        chunk_cut = buffer_position > 0
                        break

                    if num_rx_samples <= 0:
                        continue
                    stats.pop("last_read_error", None)

                    # Measure what an overflow or another error dropped from the device
                    # timestamps.
                    position = device_sample_position(metadata, actual_rate)
                    if device_clock["overflowed"] or device_clock["check"]:
                        # Nothing of this chunk is stored yet, or the cut would have
                        # ended it: the loss sits just before its first sample.
                        lost = 0
                        if position is not None and device_clock["expected"] is not None:
                            lost = max(0, int(round(position - device_clock["expected"])))
                        stats["lost_samples"] += lost
                        lost_before_chunk += lost
                        # An overflow always leaves a gap. Another error leaves one when
                        # the device clock shows it.
                        if device_clock["overflowed"] or lost > 0:
                            gap_before_chunk = True
                        device_clock["overflowed"] = False
                        device_clock["check"] = False
                    device_clock["expected"] = (
                        position + num_rx_samples if position is not None else None
                    )

                    # The samples are already in place; a short read just advances.
                    buffer_position += num_rx_samples

                    stats["samples_read"] += num_rx_samples
                    stats["last_activity"] = time.time()

                now = time.time()
                if now - last_overflow_log >= OVERFLOW_LOG_INTERVAL:
                    if stats["overflows"] > overflows_logged:
                        logger.warning(
                            f"Receiver overflows: {stats['overflows'] - overflows_logged} in the "
                            f"last {OVERFLOW_LOG_INTERVAL:.0f} s, {stats['overflows']} in total, "
                            f"{stats['lost_samples']} samples lost in total"
                        )
                        overflows_logged = stats["overflows"]
                    last_overflow_log = now

                if buffer_position < num_samples and not chunk_cut:
                    # Nothing is delivered; a measured loss stays with the next chunk.
                    logger.warning(
                        f"Not enough samples accumulated: {buffer_position}/{num_samples}"
                    )
                    time.sleep(0.005)
                    continue

                samples = samples_buffer[0, :buffer_position]
                samples = require_complex64(samples, source="uhd-worker")
                chunk_sample_count = len(samples)
                chunk_id = stream_chunk_id
                # A loss before this chunk moves its start, so consumers see the jump.
                chunk_lost_before, lost_before_chunk = lost_before_chunk, 0
                chunk_follows_gap, gap_before_chunk = gap_before_chunk, False
                chunk_start_sample = stream_sample_index + chunk_lost_before
                stream_chunk_id += 1
                stream_sample_index = chunk_start_sample + chunk_sample_count

                # Stream IQ data to consumers (FFT processor, demodulators, etc.)
                # Broadcast to both queues so FFT and demodulation can work independently
                if has_iq_consumers:
                    timestamp = time.time()
                    # Both messages share one array: it is never written again, and
                    # each queue serializes it on its own.
                    demod_message = {
                        "samples": samples,
                        # `center_freq` is intentionally logical (not RF/LO).
                        # Demod/decoder translation should use this invariant field.
                        "center_freq": logical_center_freq,
                        "logical_center_freq_hz": logical_center_freq,
                        "rf_center_freq_hz": actual_freq,
                        "dsp_shift_hz": 0.0,
                        "offset_freq_hz": offset_freq,
                        "sample_rate": actual_rate,
                        "timestamp": timestamp,
                        "stream_chunk_id": chunk_id,
                        "stream_start_sample": chunk_start_sample,
                        "stream_sample_count": chunk_sample_count,
                    }
                    if chunk_follows_gap:
                        # Samples are missing just before this chunk. The count is 0
                        # when the device gave no timestamps to measure the loss with.
                        demod_message["stream_discontinuity"] = True
                        demod_message["stream_lost_samples"] = chunk_lost_before
                    if iq_queue_fft is not None:
                        # The FFT queue (waterfall display) also carries the FFT settings.
                        iq_message = {
                            **demod_message,
                            "config": {
                                "fft_size": fft_size,
                                "fft_window": fft_window,
                                "fft_averaging": fft_averaging,
                                "fft_overlap_percent": fft_overlap_percent,
                                "fft_overlap_depth": fft_overlap_depth,
                            },
                        }
                        pending_deliveries.append((iq_queue_fft, iq_message))
                    if iq_queue_demod is not None:
                        pending_deliveries.append((iq_queue_demod, demod_message))

            except Exception as e:
                error_msg = format_device_error(
                    "UHD", "receiving samples", e, serial=config.get("serial_number")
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

                # Short pause before retrying
                time.sleep(0.1)  # Reduced from 1 second

        # The last finished chunk has no following read to trigger its delivery.
        deliver_pending()

    except Exception as e:
        error_msg = format_device_error("UHD", stage, e, serial=config.get("serial_number"))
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
        # Stop the stream first: nothing reads it any more, and a device left
        # streaming through the pause below only overflows.
        logger.info(f"Cleaning up resources for SDR {sdr_id}...")
        if streamer:
            try:
                stream_cmd = uhd.types.StreamCMD(uhd.types.StreamMode.stop_cont)
                streamer.issue_stream_cmd(stream_cmd)
                logger.info("UHD streaming stopped")
            except Exception as e:
                logger.error(f"Error stopping UHD streaming: {str(e)}")

        # Sleep for 1 second to allow the main process to read the data queue messages
        time.sleep(1)

        # Send termination signal
        data_queue.put(
            {
                "type": "terminated",
                "client_id": client_id,
                "sdr_id": sdr_id,
                "timestamp": time.time(),
            }
        )

        logger.info("UHD worker process terminated")


# Seconds between the log lines that summarise receiver overflows.
OVERFLOW_LOG_INTERVAL = 10.0

# Restarts of the RX stream that may fail in a row before the worker gives up.
MAX_STREAM_RESTART_ATTEMPTS = 3

# Receive buffer of the USB transport, in frames. The driver's default of 16
# overflowed on a B210 at 10 MS/s; 128 did not.
UHD_NUM_RECV_FRAMES = 128


def with_receive_buffer(device_args):
    """Add the receive buffer size to the arguments the device is opened with.

    The B200 driver sizes its transport when the device is opened and reads
    num_recv_frames from these arguments; as a stream argument it has no effect.
    A value that is already present is kept.
    """
    parts = [part.strip() for part in (device_args or "").split(",") if part.strip()]
    if any(part.split("=", 1)[0].strip() == "num_recv_frames" for part in parts):
        return ",".join(parts)
    return ",".join([*parts, f"num_recv_frames={UHD_NUM_RECV_FRAMES}"])


# Target blocks per second for constant rate streaming
TARGET_BLOCKS_PER_SEC = 15


def calculate_samples_per_scan(sample_rate, fft_size):
    """Calculate number of samples per scan for constant block rate streaming."""
    if fft_size is None:
        fft_size = 16384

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
