"""The FFT processor skips chunks shorter than the FFT size under every setting."""

import queue
import threading

import numpy as np
import pytest

from fft import processor

FFT_SIZE = 1024


class FeedQueue:
    """Hands out the given messages, then stops the processor."""

    def __init__(self, messages, stop_event):
        self.messages = list(messages)
        self.stop_event = stop_event

    def get(self, timeout=None):
        if self.messages:
            return self.messages.pop(0)
        self.stop_event.set()
        raise queue.Empty


def _chunk(count, averaging, overlap_percent):
    rng = np.random.default_rng(count)
    samples = (rng.normal(size=count) + 1j * rng.normal(size=count)).astype(np.complex64)
    return {
        "samples": samples,
        "center_freq": 100e6,
        "sample_rate": 2.048e6,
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
def test_chunk_shorter_than_the_fft_is_skipped(monkeypatch, averaging, overlap_percent):
    monkeypatch.setattr(processor.time, "sleep", lambda _seconds: None)
    # Recorded directly: the app's logging setup can keep records away from caplog.
    errors = []
    monkeypatch.setattr(
        processor.logger, "error", lambda message, *_a, **_k: errors.append(message)
    )
    monkeypatch.setattr(processor.logger, "exception", lambda *_a, **_k: None)
    stop_event = threading.Event()
    # A short chunk, as a source delivers when it cuts a chunk at an overflow,
    # between full ones.
    sizes = [4 * FFT_SIZE, 300, 4 * FFT_SIZE] + [4 * FFT_SIZE] * averaging
    iq_queue = FeedQueue([_chunk(size, averaging, overlap_percent) for size in sizes], stop_event)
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
