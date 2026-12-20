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
import queue
import threading
import time
import warnings
from ctypes import string_at
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import psutil

from common.errors import format_device_error
from common.iqsamples import bytes_to_iq, require_complex64

# Suppress a very specific third-party warning emitted at import-time by pyrtlsdr
# Context: pyrtlsdr (or its transitive imports) currently uses setuptools.pkg_resources,
# which is deprecated and scheduled for removal. We keep Setuptools pinned (<81) to avoid
# breakage, and we filter only this exact warning to keep logs clean until upstream fixes it.
# Remove this filter once pyrtlsdr stops using pkg_resources.
warnings.filterwarnings(
    "ignore",
    category=UserWarning,
    message=r"pkg_resources is deprecated as an API",
)
import rtlsdr  # noqa: E402 - import after warning filter by design

from workers.rtlsdrtcpclient import RtlSdrTcpClient  # noqa: E402 - follows filtered import

if not rtlsdr.RTLSDR_CLIENT_MODE:
    from rtlsdr.librtlsdr import rtlsdr_read_async_cb_t
    from rtlsdr.rtlsdr import LibUSBError

    class _UsbRtlSdr(rtlsdr.RtlSdr):
        defer_close = False

        def close(self) -> None:
            # pyrtlsdr calls close() before raising on some setting errors.
            # Once the reader starts, only the worker may release the handle.
            if not self.defer_close:
                super().close()

    # Keep the optional constructor separate from its type for client-only installs.
    UsbRtlSdr: Optional[type[_UsbRtlSdr]] = _UsbRtlSdr
else:
    # pyrtlsdr in client mode has no USB class, so only rtl_tcp can be used.
    UsbRtlSdr = None

# Configure logging for the worker process
logger = logging.getLogger("rtlsdr-worker")


def _format_worker_error(stage: str, error: Exception, config: Dict[str, Any]) -> str:
    """Add the attempted USB serial or rtl_tcp endpoint to the native error."""
    backend = "RTL-SDR"
    context: Dict[str, Any] = {}
    if isinstance(config, dict) and config:
        if config.get("connection_type") == "tcp":
            backend = "RTL-SDR TCP"
            host = config.get("host", "127.0.0.1")
            port = config.get("port", 1234)
            context["endpoint"] = f"{host}:{port}"
        else:
            backend = "RTL-SDR USB"
            context["serial"] = config.get("serial_number")
    return str(format_device_error(backend, stage, error, **context))


# librtlsdr hands USB samples over in blocks of this many bytes (32768 IQ samples).
USB_BLOCK_BYTES = 65536
# Blocks that may wait for the worker loop: about a second at the highest sample rate.
MAX_PENDING_BLOCKS = 128
# How long shutdown waits for the reader thread to leave librtlsdr after a cancel.
READER_STOP_TIMEOUT = 5.0


def reset_usb_buffer(sdr) -> None:
    """Empty the dongle's sample buffer, as librtlsdr requires before a read starts.

    pyrtlsdr does this once when the device is opened. The dongle fills its buffer from
    then on, so a stream started later began with stale samples followed by a jump.
    """
    result = rtlsdr.librtlsdr.rtlsdr_reset_buffer(sdr.dev_p)
    if result < 0:
        raise IOError(f"Could not reset the RTL-SDR sample buffer (code {result})")


def read_usb_async(sdr, on_block, block_bytes: int) -> None:
    """Read without letting pyrtlsdr close the handle when a native call fails."""

    @rtlsdr_read_async_cb_t
    def receive(buffer, length, _context):
        on_block(string_at(buffer, length))

    result = rtlsdr.librtlsdr.rtlsdr_read_async(sdr.dev_p, receive, None, 0, block_bytes)
    if result < 0:
        raise LibUSBError(result, f"Could not read {block_bytes} bytes")


class UsbSampleReader:
    """Keeps a USB RTL-SDR streaming on its own thread.

    A synchronous read leaves nothing listening on USB between two calls, and the dongle
    drops whatever arrives in that gap. librtlsdr's asynchronous reader keeps transfers
    queued the whole time; its blocks are buffered here until the worker loop takes them.
    """

    def __init__(self, sdr):
        self._sdr = sdr
        # Each block comes with the number of samples dropped just before it.
        self._blocks: "queue.Queue[Tuple[bytes, int]]" = queue.Queue(maxsize=MAX_PENDING_BLOCKS)
        # Blocks already taken off the queue but not yet handed out as a chunk.
        self._pending: List[bytes] = []
        self._pending_bytes = 0
        self._thread: Optional[threading.Thread] = None
        self._error: Optional[BaseException] = None
        self._reading = threading.Event()
        self._stopping = False
        self._discard_first_block = True
        # Samples discarded because the worker loop did not keep up. Counted separately
        # on the reader thread and on the worker's, so neither needs a lock.
        self._lost_on_arrival = 0
        self._lost_on_read = 0
        # Reader thread: samples dropped since the last block that was queued.
        self._dropped_since_block = 0
        # Worker thread: samples missing just before the next chunk.
        self._gap_before_chunk = 0

    @property
    def lost_samples(self) -> int:
        return self._lost_on_arrival + self._lost_on_read

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="rtlsdr-usb-reader", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            # Start from an empty buffer so the first chunk has no stale samples in it.
            reset_usb_buffer(self._sdr)
            if self._stopping:
                return
            # Blocks until the read is cancelled or the device fails.
            self._reading.set()
            read_usb_async(self._sdr, self._on_block, USB_BLOCK_BYTES)
            if not self._stopping:
                self._error = IOError("RTL-SDR stream ended unexpectedly")
        except Exception as e:
            self._error = e
        finally:
            self._reading.clear()

    def _on_block(self, raw: bytes) -> None:
        if not raw or self._stopping:
            return
        if self._discard_first_block:
            # A startup discontinuity can survive the reset in the first USB block.
            # Start the published stream and its sample numbering with the next block.
            self._discard_first_block = False
            return
        try:
            self._blocks.put_nowait((raw, self._dropped_since_block))
            self._dropped_since_block = 0
        except queue.Full:
            # Remember the hole so the next block that fits can say where it is.
            dropped = len(raw) // 2
            self._dropped_since_block += dropped
            self._lost_on_arrival += dropped

    def read(self, num_samples: int, timeout: float = 0.5) -> Optional[np.ndarray]:
        """Return the next num_samples samples, or None if they have not arrived in time.

        A chunk never spans a hole in the stream; take_gap() tells how many samples are
        missing just before the chunk returned here.
        """
        needed = 2 * num_samples
        deadline = time.monotonic() + timeout
        while self._pending_bytes < needed:
            try:
                block, dropped_before = self._blocks.get(
                    timeout=max(deadline - time.monotonic(), 0)
                )
            except queue.Empty:
                if self._thread is None or not self._thread.is_alive():
                    raise self._error or IOError("RTL-SDR stream is not running")
                return None
            if dropped_before:
                # The samples held so far end at the hole and cannot fill a chunk, so
                # they are given up too and the chunk starts after the hole.
                partial = self._pending_bytes // 2
                self._lost_on_read += partial
                self._gap_before_chunk += partial + dropped_before
                self._pending = []
                self._pending_bytes = 0
            self._pending.append(block)
            self._pending_bytes += len(block)

        data = self._pending[0] if len(self._pending) == 1 else b"".join(self._pending)
        rest = data[needed:]
        self._pending = [rest] if rest else []
        self._pending_bytes = len(rest)
        return bytes_to_iq(data, needed)

    def take_gap(self) -> int:
        """Samples missing between the chunk read() last returned and the one before it."""
        gap, self._gap_before_chunk = self._gap_before_chunk, 0
        return gap

    def drain(self) -> None:
        """Discard buffered samples, for example those captured before a retune."""
        # Count the intentional discards in the stream index. Overflow drops in
        # queued gap markers are already included in lost_samples.
        self._gap_before_chunk += self._pending_bytes // 2
        self._pending = []
        self._pending_bytes = 0
        for _ in range(self._blocks.qsize()):
            try:
                block, dropped_before = self._blocks.get_nowait()
            except queue.Empty:
                return
            self._gap_before_chunk += len(block) // 2 + dropped_before

    def stop(self) -> bool:
        """Cancel the read and wait for the reader thread; False if it is still running.

        The thread is inside librtlsdr until the read returns, so the device must not
        be closed while this reports False.
        """
        thread = self._thread
        if thread is None or not thread.is_alive():
            return True
        self._stopping = True
        deadline = time.monotonic() + READER_STOP_TIMEOUT
        while thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if self._reading.is_set():
                # The read thread may still be entering librtlsdr. A failed native
                # cancel can be retried without pyrtlsdr closing the handle.
                if rtlsdr.librtlsdr.rtlsdr_cancel_async(self._sdr.dev_p) == 0:
                    thread.join(max(deadline - time.monotonic(), 0))
                    break
            thread.join(min(remaining, 0.05))
        return not thread.is_alive()


def rtlsdr_worker_process(
    config_queue, data_queue, stop_event, iq_queue_fft=None, iq_queue_demod=None
):
    """
    Worker process for RTL-SDR operations.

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

    # Default configuration
    sdr = None
    usb_sdr: Optional[_UsbRtlSdr] = None
    reader: Optional[UsbSampleReader] = None
    sdr_id = None
    client_id = None
    config: Dict[str, Any] = {}
    stage = "reading initial configuration"

    logger.info(f"RTL-SDR worker process started for SDR {sdr_id} for client {client_id}")

    try:
        # Wait for initial configuration
        logger.info(f"Waiting for initial configuration for SDR {sdr_id} for client {client_id}...")
        config = config_queue.get()
        logger.info(f"Initial configuration: {config}")
        new_config = config
        old_config = config

        # Configure the SDR device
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

        # Connect to the RTL-SDR device
        stage = "opening device"
        if config.get("connection_type") == "tcp":
            hostname = config.get("host", "127.0.0.1")
            port = config.get("port", 1234)
            logger.info(f"Connecting to RTL-SDR TCP server at {hostname}:{port}...")
            sdr = RtlSdrTcpClient(hostname=hostname, port=port)
            sdr.connect()

        else:
            if UsbRtlSdr is None:
                raise RuntimeError("RTL-SDR USB is unavailable in client-only mode")
            serial_number = config.get("serial_number")
            if serial_number in (None, "", 0):
                # No serial is stored for this device, and callers pass 0 for that.
                # The library can only look up a serial given as text, so open the
                # first dongle instead.
                logger.info("Connecting to the first RTL-SDR over USB (no serial number set)...")
                usb_sdr = UsbRtlSdr()
            else:
                logger.info(f"Connecting to RTL-SDR with serial number {serial_number} over USB...")
                usb_sdr = UsbRtlSdr(serial_number=str(serial_number))
            sdr = usb_sdr

        if sdr is None:
            raise RuntimeError("RTL-SDR device initialization failed")

        # Configure the device
        stage = "configuring receiver"
        offset_freq = config.get("offset_freq", 0)
        # Frequency contract:
        # - logical_center_freq: user-facing "true RF" center used by demod/decoders
        # - sdr.center_freq: hardware RF tune center after converter offset compensation
        # Keep these distinct so offset changes do not redefine downstream frequency semantics.
        logical_center_freq = config.get("center_freq", 100e6)
        sdr.center_freq = logical_center_freq + offset_freq
        # Rate changes are detected against the requested rate: the rate the dongle
        # reports can differ slightly from the request, which would make every
        # configuration update look like a rate change.
        requested_rate = config.get("sample_rate", 2.048e6)
        sdr.sample_rate = requested_rate
        # Later updates only send the switches that change, so they are all set
        # here. rtl_tcp keeps them from the previous connection, so a switch that
        # is off is sent as well.
        tuner_agc = bool(config.get("tuner_agc", False))
        # On the usual R820T and R828D tuners, librtlsdr sets the gain to 0 dB when it
        # switches to manual gain. So the gain comes after the gain mode.
        sdr.set_manual_gain_enabled(not tuner_agc)
        if not tuner_agc:
            sdr.gain = config.get("gain", 25.4)
        sdr.set_agc_mode(bool(config.get("rtl_agc", False)))
        sdr.set_bias_tee(bool(config.get("bias_t", False)))

        logger.info(
            "RTL-SDR configured: "
            f"sample_rate={sdr.sample_rate}, logical_center_freq={logical_center_freq}, "
            f"rf_center_freq={sdr.center_freq}, gain={sdr.gain}, offset_freq={offset_freq}"
        )

        # Calculate the number of samples based on sample rate
        num_samples = calculate_samples_per_scan(sdr.sample_rate, fft_size)

        # USB devices stream on a reader thread; rtl_tcp is buffered by the socket.
        if usb_sdr is not None:
            reader = UsbSampleReader(usb_sdr)
            usb_sdr.defer_close = True
            reader.start()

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
            "lost_samples": 0,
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
                if reader is not None and reader.lost_samples != stats["lost_samples"]:
                    logger.warning(
                        "RTL-SDR worker fell behind: "
                        f"{reader.lost_samples - stats['lost_samples']} samples discarded"
                    )
                    stats["lost_samples"] = reader.lost_samples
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
            try:
                if not config_queue.empty():
                    new_config = config_queue.get_nowait()

                    if "sample_rate" in new_config:
                        if requested_rate != new_config["sample_rate"]:
                            sdr.sample_rate = new_config["sample_rate"]

                            # Calculate the number of samples based on sample rate
                            num_samples = calculate_samples_per_scan(sdr.sample_rate, fft_size)
                            # Samples buffered so far were taken at the old rate.
                            if reader is not None:
                                reader.drain()
                            # A failed readback must not skip buffer setup on retry.
                            requested_rate = new_config["sample_rate"]

                            logger.info(f"Updated sample rate: {sdr.sample_rate}")

                    if "center_freq" in new_config:
                        if logical_center_freq != new_config["center_freq"]:
                            sdr.center_freq = new_config["center_freq"] + offset_freq
                            logical_center_freq = new_config["center_freq"]
                            # Do not publish samples from the old tuning under the new one.
                            if reader is not None:
                                reader.drain()
                            logger.info(
                                f"Updated center frequency: logical={logical_center_freq}, rf={sdr.center_freq}"
                            )

                    if "fft_size" in new_config:
                        if old_config.get("fft_size", 0) != new_config["fft_size"]:
                            fft_size = new_config["fft_size"]
                            # Update num_samples when FFT size changes
                            num_samples = calculate_samples_per_scan(sdr.sample_rate, fft_size)
                            logger.info(f"Updated FFT size: {fft_size}, num_samples: {num_samples}")

                    if "fft_window" in new_config:
                        if old_config.get("fft_window", None) != new_config["fft_window"]:
                            fft_window = new_config["fft_window"]
                            logger.info(f"Updated FFT window: {fft_window}")

                    if "fft_averaging" in new_config:
                        if old_config.get("fft_averaging", 4) != new_config["fft_averaging"]:
                            fft_averaging = new_config["fft_averaging"]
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

                    if "bias_t" in new_config:
                        if old_config.get("bias_t", None) != new_config["bias_t"]:
                            sdr.set_bias_tee(new_config["bias_t"])
                            logger.info(f"Updated bias-T: {new_config['bias_t']}")

                    if "rtl_agc" in new_config:
                        if old_config.get("rtl_agc", None) != new_config["rtl_agc"]:
                            sdr.set_agc_mode(new_config["rtl_agc"])
                            logger.info(f"Updated RTL AGC: {new_config['rtl_agc']}")

                    if "tuner_agc" in new_config:
                        if old_config.get("tuner_agc", None) != new_config["tuner_agc"]:
                            sdr.set_manual_gain_enabled(not new_config["tuner_agc"])  # Tuner AGC
                            logger.info(f"Updated tuner AGC: {new_config['tuner_agc']}")

                        if not new_config["tuner_agc"]:
                            sdr.gain = new_config["gain"]

                    if "offset_freq" in new_config:
                        if old_config.get("offset_freq", 0) != new_config["offset_freq"]:
                            sdr.center_freq = logical_center_freq + new_config["offset_freq"]
                            offset_freq = new_config["offset_freq"]
                            if reader is not None:
                                reader.drain()
                            logger.info(
                                f"Updated offset frequency: offset={offset_freq}, logical={logical_center_freq}, rf={sdr.center_freq}"
                            )

                    old_config = new_config

            except Exception as e:
                error_msg = _format_worker_error("updating configuration", e, config)
                logger.exception(error_msg)

                # Send error back to the main process
                if data_queue:
                    data_queue.put(
                        {
                            "type": "error",
                            "client_id": client_id,
                            "message": error_msg,
                            "timestamp": time.time(),
                        }
                    )

            try:

                # Read samples
                if reader is not None:
                    samples = reader.read(num_samples)
                    if samples is None:
                        # Nothing yet; go round again so stop and config stay responsive.
                        continue
                else:
                    samples = sdr.read_samples(num_samples)
                stats["samples_read"] += len(samples)
                stats["last_activity"] = time.time()

                # Enforce pipeline contract: workers publish complex64 IQ samples.
                samples = require_complex64(samples, source="rtlsdr-worker")

                # Remove DC offset. This returns a new array, which both queues
                # share: each copies it as it sends it and nothing changes it later.
                samples = remove_dc_offset(samples)
                chunk_sample_count = len(samples)
                if reader is not None:
                    # Samples dropped before this chunk leave a hole in the numbering,
                    # which is how the recorder and the decoders notice the loss.
                    stream_sample_index += reader.take_gap()
                chunk_id = stream_chunk_id
                chunk_start_sample = stream_sample_index
                stream_chunk_id += 1
                stream_sample_index += chunk_sample_count

                # Broadcast IQ samples to consumers (FFT processor and demodulators)
                if has_iq_consumers:
                    # Message format: IQ samples + metadata
                    timestamp = time.time()

                    # Broadcast to FFT queue (for waterfall display)
                    if iq_queue_fft is not None:
                        try:
                            if not iq_queue_fft.full():
                                iq_message = {
                                    "samples": samples,
                                    # `center_freq` is intentionally logical (not hardware RF).
                                    # Downstream DSP computes translation against this field.
                                    "center_freq": logical_center_freq,
                                    "logical_center_freq_hz": logical_center_freq,
                                    "rf_center_freq_hz": sdr.center_freq,
                                    "dsp_shift_hz": 0.0,
                                    "offset_freq_hz": offset_freq,
                                    "sample_rate": sdr.sample_rate,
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
                                demod_message = {
                                    "samples": samples,
                                    "center_freq": logical_center_freq,
                                    "logical_center_freq_hz": logical_center_freq,
                                    "rf_center_freq_hz": sdr.center_freq,
                                    "dsp_shift_hz": 0.0,
                                    "offset_freq_hz": offset_freq,
                                    "sample_rate": sdr.sample_rate,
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
                error_msg = _format_worker_error("reading samples", e, config)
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
        error_msg = _format_worker_error(stage, e, config)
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
        # Stop streaming first so the device is not left running during the pause below.
        reader_stopped = reader.stop() if reader is not None else True

        # Sleep for 1 second to allow the main process to read the data queue messages
        time.sleep(1)

        # Clean up resources
        logger.info(f"Cleaning up resources for SDR {sdr_id}...")
        if sdr and not reader_stopped:
            # The reader thread is still inside librtlsdr. Closing now would free the
            # USB handle under it; the handle is released when this process exits.
            logger.error(
                f"RTL-SDR reader for {sdr_id} did not stop; leaving the device open until exit"
            )
        elif sdr:
            try:
                if reader is not None and usb_sdr is not None:
                    usb_sdr.defer_close = False
                sdr.close()
                logger.info(f"RTL-SDR device with id {sdr_id} closed")
            except Exception as e:
                logger.error(f"Error closing RTL-SDR device with id {sdr_id}: {str(e)}")

        # Send termination signal
        data_queue.put(
            {
                "type": "terminated",
                "client_id": client_id,
                "sdr_id": sdr_id,
                "timestamp": time.time(),
            }
        )

        logger.info("RTL-SDR worker process terminated")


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
