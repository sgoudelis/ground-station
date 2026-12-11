"""Short IQ chunks remain safe with paced FFT output under every setting."""

import queue
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from fft import processor

FFT_SIZE = 1024


class FeedQueue:
    """Advance a virtual clock as samples arrive, then drain the paced output."""

    def __init__(self, messages, stop_event):
        self.messages = list(messages)
        self.stop_event = stop_event
        self.now = 0.0
        self.next_arrival = len(self.messages[0]["samples"]) / self.messages[0]["sample_rate"]
        self.finish_at = sum(len(item["samples"]) / item["sample_rate"] for item in messages) + 1

    def get(self, timeout=None):
        deadline = self.now + timeout
        if self.messages and self.next_arrival <= deadline:
            self.now = self.next_arrival
            message = self.messages.pop(0)
            if self.messages:
                self.next_arrival += (
                    len(self.messages[0]["samples"]) / self.messages[0]["sample_rate"]
                )
            return message
        self.now = deadline
        if not self.messages and self.now >= self.finish_at:
            self.stop_event.set()
        raise queue.Empty


def _chunk(count, averaging, overlap_percent):
    rng = np.random.default_rng(count)
    samples = (rng.normal(size=count) + 1j * rng.normal(size=count)).astype(np.complex64)
    return {
        "samples": samples,
        "center_freq": 100e6,
        "sample_rate": 32768,
        "timestamp": 0.0,
        "config": {
            "fft_size": FFT_SIZE,
            "fft_window": "hanning",
            "fft_averaging": averaging,
            "fft_overlap_percent": overlap_percent,
            "fft_overlap_depth": 4,
        },
    }


@pytest.mark.parametrize(
    "averaging, overlap_percent",
    [(1, 0), (1, 50), (2, 0), (2, 50), (6, 75)],
)
@pytest.mark.parametrize("gap", [0, 2 * FFT_SIZE])
def test_chunk_shorter_than_the_fft_is_safe(monkeypatch, averaging, overlap_percent, gap):
    # Recorded directly: the app's logging setup can keep records away from caplog.
    errors = []
    monkeypatch.setattr(
        processor.logger, "error", lambda message, *_a, **_k: errors.append(message)
    )
    monkeypatch.setattr(
        processor.logger, "exception", lambda message, *_a, **_k: errors.append(message)
    )
    stop_event = threading.Event()
    # Exercise both continuous short reads and a partial chunk after a known gap.
    sizes = [4 * FFT_SIZE, 300, 4 * FFT_SIZE] + [4 * FFT_SIZE] * averaging
    messages = []
    start = 0
    for size in sizes:
        if size < FFT_SIZE:
            start += gap
        message = _chunk(size, averaging, overlap_percent)
        message["stream_start_sample"] = start
        messages.append(message)
        start += size
    iq_queue = FeedQueue(messages, stop_event)
    # Replace only the processor's clock; psutil and pytest keep their real clocks.
    monkeypatch.setattr(
        processor,
        "time",
        SimpleNamespace(
            monotonic=lambda: iq_queue.now,
            time=time.time,
            perf_counter_ns=time.perf_counter_ns,
        ),
    )
    data_queue: queue.Queue = queue.Queue()

    processor.fft_processor_process(iq_queue, data_queue, stop_event, "client")

    assert errors == []
    frames = [item for item in data_queue.queue if item["type"] == "fft_data"]
    assert frames
    # Every frame is a whole FFT of finite power values.
    for frame in frames:
        power = np.frombuffer(frame["data"], dtype=np.float32)
        assert len(power) == FFT_SIZE
        assert np.isfinite(power).all()
