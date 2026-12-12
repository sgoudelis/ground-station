# Copyright (c) 2026 Efstratios Goudelis

"""Synthetic SDR worker using the same IQ and status messages as physical SDRs."""

import logging
import time
from queue import Empty, Full
from typing import Any

import psutil

from hardware.synthetic import SyntheticSignal
from workers.configuration import ConfigurationInbox, report_configuration_failure

logger = logging.getLogger("synthetic-worker")


def _receiver_status(signal):
    return {
        "frequency_hz": signal.config.center_freq,
        "sample_rate": signal.config.sample_rate,
        "gain_db": signal.config.gain,
        "antenna": "RX",
        "errors": {},
        "timestamp": time.time(),
    }


def _report_configuration(data_queue, signal, config):
    data_queue.put({"type": "receiver", "status": _receiver_status(signal)})
    data_queue.put({"type": "config-applied", "config_revision": config.get("config_revision", 0)})


def synthetic_worker_process(
    config_queue, data_queue, stop_event, iq_queue_fft=None, iq_queue_demod=None
):
    config: dict[str, Any] = {}
    stats: dict[str, Any] = {
        "samples_read": 0,
        "iq_chunks_out": 0,
        "queue_drops": 0,
        "lost_samples": 0,
        "read_errors": 0,
        "errors": 0,
        "last_activity": None,
        "cpu_percent": 0.0,
        "memory_mb": 0.0,
        "memory_percent": 0.0,
    }
    try:
        # Startup must remain interruptible even if the caller never configures us.
        while not stop_event.is_set():
            try:
                config = config_queue.get(timeout=0.1)
                break
            except Empty:
                continue
        if stop_event.is_set():
            return
        signal = SyntheticSignal(config)
        inbox = ConfigurationInbox(config_queue)
        process = psutil.Process()
        data_queue.put(
            {
                "type": "streamingstart",
                "client_id": config.get("client_id"),
                "timestamp": time.time(),
            }
        )
        _report_configuration(data_queue, signal, config)
        chunk_id = 0
        next_due = time.monotonic()
        last_stats = -float("inf")
        while not stop_event.is_set():
            update = inbox.get()
            if update is not None:
                candidate = {**config, **update}
                try:
                    signal.configure(candidate)
                except (ValueError, TypeError) as error:
                    report_configuration_failure(
                        data_queue, update, _receiver_status(signal), str(error)
                    )
                else:
                    config = candidate
                    next_due = time.monotonic()
                    _report_configuration(data_queue, signal, config)

            options = signal.config.options
            if options.max_chunks and chunk_id >= options.max_chunks:
                break
            if options.error_after_chunks and chunk_id >= options.error_after_chunks:
                raise RuntimeError("Injected Synthetic SDR read failure")
            if (
                chunk_id
                and options.stall_every_chunks
                and chunk_id % options.stall_every_chunks == 0
            ):
                if stop_event.wait(options.stall_seconds):
                    break
                next_due = time.monotonic()
            if chunk_id and options.gap_every_chunks and chunk_id % options.gap_every_chunks == 0:
                signal.skip(options.gap_samples)
                stats["lost_samples"] += options.gap_samples
                if options.realtime:
                    next_due += options.gap_samples / signal.config.sample_rate

            start_sample = signal.sample_index
            samples = signal.read()
            stats["samples_read"] += len(samples)
            stats["last_activity"] = time.time()
            message = {
                "samples": samples,
                "center_freq": signal.config.center_freq,
                "logical_center_freq_hz": signal.config.center_freq,
                "rf_center_freq_hz": signal.config.center_freq,
                "dsp_shift_hz": 0.0,
                "offset_freq_hz": 0.0,
                "sample_rate": signal.config.sample_rate,
                "timestamp": time.time(),
                "stream_chunk_id": chunk_id,
                "stream_start_sample": start_sample,
                "stream_sample_count": len(samples),
                "config": {
                    "fft_size": signal.config.fft_size,
                    "fft_window": config.get("fft_window") or "hanning",
                    "fft_averaging": config.get("fft_averaging") or 1,
                    "fft_overlap_percent": config.get("fft_overlap_percent") or 0,
                    "fft_overlap_depth": config.get("fft_overlap_depth") or 16,
                },
            }
            for output in (iq_queue_fft, iq_queue_demod):
                if output is not None:
                    try:
                        output.put_nowait(dict(message))
                        stats["iq_chunks_out"] += 1
                    except Full:
                        # Capture numbering advances even when a consumer falls behind.
                        stats["queue_drops"] += 1
            chunk_id += 1

            now = time.monotonic()
            if now - last_stats >= 1:
                stats["cpu_percent"] = process.cpu_percent()
                stats["memory_mb"] = process.memory_info().rss / (1024 * 1024)
                stats["memory_percent"] = process.memory_percent()
                data_queue.put(
                    {
                        "type": "stats",
                        "sdr_id": config.get("sdr_id"),
                        "client_id": config.get("client_id"),
                        "stats": dict(stats),
                        "timestamp": time.time(),
                    }
                )
                last_stats = now
            if options.realtime:
                next_due += len(samples) / signal.config.sample_rate
                # Bound catch-up after a stalled host instead of emitting a burst.
                if now - next_due > 0.5:
                    next_due = now + len(samples) / signal.config.sample_rate
                if stop_event.wait(max(0, next_due - time.monotonic())):
                    break
    except Exception as error:
        logger.exception("Synthetic SDR failed")
        stats["errors"] += 1
        data_queue.put(
            {
                "type": "error",
                "client_id": config.get("client_id"),
                "message": str(error),
                "timestamp": time.time(),
            }
        )
    finally:
        # Explicit shutdown can stop both consumers before this producer exits.
        # Natural EOF still lets multiprocessing flush all queued samples.
        if stop_event.is_set():
            for output in (iq_queue_fft, iq_queue_demod):
                cancel_join = getattr(output, "cancel_join_thread", None)
                if cancel_join is not None:
                    cancel_join()
        data_queue.put(
            {
                "type": "stats",
                "sdr_id": config.get("sdr_id"),
                "client_id": config.get("client_id"),
                "stats": dict(stats),
                "timestamp": time.time(),
            }
        )
        data_queue.put(
            {
                "type": "terminated",
                "sdr_id": config.get("sdr_id"),
                "client_id": config.get("client_id"),
                "timestamp": time.time(),
            }
        )
