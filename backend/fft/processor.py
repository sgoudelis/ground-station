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
from collections import deque
from queue import Empty, Full
from typing import Any, NotRequired, TypedDict

import numpy as np
import psutil

from common.sdrconfig import DEFAULT_FFT_TARGET_RATE
from fft.averager import FFTAverager
from fft.cadence import FFTCadence
from monitoring.timing import TimingCollector, bind_enabled_event
from workers.common import window_functions

logger = logging.getLogger("fft-processor")

# The output queue is shared with receiver and decoder messages.
FFT_OUTPUT_BACKLOG_LIMIT = 64
MAX_BUFFERED_ROWS = 64


class _FFTStats(TypedDict):
    iq_chunks_in: int
    iq_samples_in: int
    fft_results_out: int
    queue_timeouts: int
    output_drops: int
    late_rows: int
    last_activity: float | None
    errors: int
    cpu_percent: float
    memory_mb: float
    memory_percent: float
    timing: NotRequired[dict[str, Any]]


def _output_backlogged(data_queue) -> bool:
    try:
        return bool(data_queue.qsize() >= FFT_OUTPUT_BACKLOG_LIMIT)
    except NotImplementedError:
        return False


def _send_due_frame(pending, data_queue, stats: _FFTStats, interval):
    now = time.monotonic()
    # Skip expired slots after an overrun so the browser does not replay a burst
    # of old spectra. A missing row is preferable to growing the display delay.
    while pending and pending[0][0] + interval <= now:
        pending.popleft()
        stats["late_rows"] += 1
    if pending and pending[0][0] <= now:
        _, frame = pending.popleft()
        if _output_backlogged(data_queue):
            stats["output_drops"] += 1
        else:
            try:
                data_queue.put_nowait(frame)
            except Full:
                stats["queue_timeouts"] += 1


def _spectrum(samples, window, stride, normalization, average_in_db):
    size = len(window)
    count = 1 + (len(samples) - size) // stride
    accumulated = np.zeros(size)
    # Align the most recent FFT with this row's scheduled sample position.
    first = (len(samples) - size) % stride
    for offset in range(first, len(samples) - size + 1, stride):
        transformed = np.fft.fft(samples[offset : offset + size] * window)
        power = np.abs(transformed) ** 2 / normalization
        accumulated += 10 * np.log10(power + 1e-10) if average_in_db else power
    accumulated /= count
    if not average_in_db:
        accumulated = 10 * np.log10(accumulated + 1e-10)
    return np.fft.fftshift(accumulated).astype(np.float32)


def _frame(client_id, averaged_fft, iq_message, seconds_before_block_end):
    frame = {
        "type": "fft_data",
        "client_id": client_id,
        "data": averaged_fft.tobytes(),
        "timestamp": time.time(),
    }
    for key in ("recording_datetime", "playback_total_seconds"):
        if key in iq_message:
            frame[key] = iq_message[key]
    if "playback_elapsed_seconds" in iq_message:
        frame["playback_elapsed_seconds"] = max(
            0.0, iq_message["playback_elapsed_seconds"] - seconds_before_block_end
        )
    if "playback_remaining_seconds" in iq_message:
        frame["playback_remaining_seconds"] = max(
            0.0, iq_message["playback_remaining_seconds"] + seconds_before_block_end
        )
    return frame


def fft_processor_process(
    iq_queue, data_queue, stop_event, client_id, timing_enabled_event=None, target_rate=None
):
    """Compute and pace waterfall rows independently of the SDR read size."""
    logger.info("FFT processor started for client %s", client_id)
    if timing_enabled_event is not None:
        bind_enabled_event(timing_enabled_event)
    timing = TimingCollector()
    settings: dict[str, Any] = {
        "fft_size": 16384,
        "fft_window": "hanning",
        "fft_averaging": 6,
        "fft_overlap_percent": 50,
        "fft_overlap_depth": 16,
    }
    averager = FFTAverager(logger, averaging_factor=settings["fft_averaging"])
    pending: deque[tuple[float, dict[str, Any]]] = deque()
    cadence = None
    stream_key = None
    rows_per_second = DEFAULT_FFT_TARGET_RATE
    stats: _FFTStats = {
        "iq_chunks_in": 0,
        "iq_samples_in": 0,
        "fft_results_out": 0,
        "queue_timeouts": 0,
        "output_drops": 0,
        "late_rows": 0,
        "last_activity": None,
        "errors": 0,
        "cpu_percent": 0.0,
        "memory_mb": 0.0,
        "memory_percent": 0.0,
    }
    process = psutil.Process()
    last_stats_send = time.monotonic()

    try:
        while not stop_event.is_set():
            try:
                rate = target_rate.value if target_rate is not None else DEFAULT_FFT_TARGET_RATE
                if rate != rows_per_second:
                    rows_per_second = rate
                    cadence = None
                    pending.clear()
                    averager.reset()

                interval = 1 / rows_per_second
                _send_due_frame(pending, data_queue, stats, interval)
                timeout = 0.1
                if pending:
                    timeout = max(0.0, min(timeout, pending[0][0] - time.monotonic()))
                try:
                    iq_message = iq_queue.get(timeout=timeout)
                except Empty:
                    iq_message = None

                if iq_message is not None:
                    config = iq_message.get("config", {})
                    if config.get("reset_averager"):
                        cadence = None
                        pending.clear()
                        averager.reset()
                        continue

                    samples = iq_message.get("samples")
                    sample_rate = float(iq_message.get("sample_rate") or 0)
                    if samples is None or len(samples) == 0 or sample_rate <= 0:
                        continue

                    stats["iq_chunks_in"] += 1
                    stats["iq_samples_in"] += len(samples)
                    stats["last_activity"] = time.time()
                    captured_at_ns = iq_message.get("pipeline_captured_at_ns")
                    if captured_at_ns is not None:
                        timing.record_duration(
                            "queue_age", (time.perf_counter_ns() - captured_at_ns) / 1_000_000.0
                        )
                    processing_started = timing.start()
                    arrival = time.monotonic()
                    for name in settings:
                        if config.get(name) is not None:
                            settings[name] = config[name]

                    fft_size = int(settings["fft_size"])
                    fft_averaging = max(1, int(settings["fft_averaging"]))
                    overlap = max(0, min(90, int(settings["fft_overlap_percent"])))
                    overlap_depth = max(1, min(64, int(settings["fft_overlap_depth"])))
                    key = (sample_rate, iq_message.get("center_freq"), *settings.values())
                    first_sample = iq_message.get("stream_start_sample")
                    if (
                        cadence is None
                        or key != stream_key
                        or (first_sample is not None and first_sample != cadence.end)
                    ):
                        stream_key = key
                        pending.clear()
                        # Never carry IQ or smoothing history across a tune, seek or gap.
                        averager.update_averaging_factor(fft_averaging)
                        averager.reset()
                        window_started = timing.start()
                        window_func = window_functions.get(
                            settings["fft_window"].lower(), np.hanning
                        )
                        window = window_func(fft_size)
                        timing.record_since("window", window_started)
                        stride = max(1, int(fft_size * (1 - overlap / 100)))
                        # Preserve the existing FFT scaling used with multi-row averaging.
                        average_in_db = fft_averaging > 1
                        window_correction = 1.0 if average_in_db and overlap else np.mean(window**2)
                        normalization = fft_size**2 * window_correction
                        depth = overlap_depth if overlap else 1
                        window_length = max(
                            fft_size,
                            min(math.ceil(sample_rate * interval), fft_size + (depth - 1) * stride),
                        )
                        cadence = FFTCadence(
                            sample_rate,
                            rows_per_second,
                            fft_size,
                            window_length,
                            first_sample or 0,
                            arrival,
                        )
                    elif not pending and cadence.next_presentation + interval <= arrival:
                        # Re-anchor after an underrun. A stalled source or drifting
                        # playback clock should not leave every future slot expired.
                        cadence.first_presentation += arrival - cadence.next_presentation + interval

                    for samples_for_row, due, seconds_before_end in cadence.windows(samples):
                        if stop_event.is_set():
                            break
                        _send_due_frame(pending, data_queue, stats, interval)
                        if due + interval <= time.monotonic():
                            stats["late_rows"] += 1
                            continue
                        transform_started = timing.start()
                        spectrum = _spectrum(
                            samples_for_row, window, stride, normalization, average_in_db
                        )
                        averaged_fft = averager.add_fft(spectrum)
                        timing.record_since("transform", transform_started)
                        if len(pending) >= MAX_BUFFERED_ROWS:
                            pending.popleft()
                            stats["late_rows"] += 1
                        pending.append(
                            (due, _frame(client_id, averaged_fft, iq_message, seconds_before_end))
                        )
                        stats["fft_results_out"] += 1

                    timing.record_since(
                        "processing", processing_started, len(samples) / sample_rate
                    )

                if time.monotonic() - last_stats_send >= 1.0:
                    stats["cpu_percent"] = process.cpu_percent()
                    stats["memory_mb"] = process.memory_info().rss / (1024 * 1024)
                    stats["memory_percent"] = process.memory_percent()
                    stats["timing"] = timing.snapshot()
                    data_queue.put_nowait(
                        {
                            "type": "stats",
                            "client_id": client_id,
                            "stats": stats.copy(),
                            "timestamp": time.time(),
                        }
                    )
                    last_stats_send = time.monotonic()
            except (OSError, EOFError):
                if not stop_event.is_set():
                    logger.exception("FFT processor queue closed for client %s", client_id)
                break
            except Exception:
                if not stop_event.is_set():
                    stats["errors"] += 1
                    logger.exception("Error processing IQ data for FFT")
                    stop_event.wait(0.1)
    finally:
        logger.info("FFT processor terminated for client %s", client_id)
