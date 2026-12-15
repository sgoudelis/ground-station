import json
import queue
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from workers import sigmfplaybackworker as worker

SAMPLE_RATE = 15000
BLOCK = 1024  # 15 kS/s with a 1024-point FFT gives 1024-sample blocks
BLOCK_SECONDS = BLOCK / SAMPLE_RATE


class FakeClock:
    """Stands in for the time module: sleeping advances the clock instead of waiting."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _play(monkeypatch, tmp_path, blocks, processing_seconds, fft_queue=None):
    """Play a recording of whole blocks; `processing_seconds(block)` is the work each one costs.

    `fft_queue` receives the waterfall chunks. Returns the published chunks, the clock and
    the time at which playback started.
    """
    samples = np.arange(blocks * BLOCK, dtype=np.float32).astype(np.complex64)
    samples.tofile(tmp_path / "pass.sigmf-data")
    (tmp_path / "pass.sigmf-meta").write_text(
        json.dumps(
            {
                "global": {"core:sample_rate": SAMPLE_RATE, "core:datatype": "cf32_le"},
                "captures": [{"core:sample_start": 0, "core:frequency": 437.5e6}],
            }
        )
    )
    monkeypatch.setenv("GS_SIGMF_ALLOWED_DIRS", str(tmp_path))
    clock = FakeClock()
    monkeypatch.setattr(worker, "time", clock)
    monkeypatch.setattr(
        worker.psutil,
        "Process",
        lambda: SimpleNamespace(
            cpu_percent=lambda: 0.0,
            memory_info=lambda: SimpleNamespace(rss=0),
            memory_percent=lambda: 0.0,
        ),
    )
    processed = []

    def costly(block_samples):
        # Reading, converting and queueing a block takes time on a real host.
        processed.append(1)
        clock.now += processing_seconds(len(processed))
        return block_samples

    monkeypatch.setattr(worker, "remove_dc_offset", costly)
    configs, messages, demod_queue = queue.Queue(), queue.Queue(), queue.Queue()
    configs.put(
        {
            "sdr_id": "playback",
            "recording_path": str(tmp_path / "pass"),
            "fft_size": BLOCK,
            "loop_playback": False,
        }
    )
    started = clock.now

    worker.sigmf_playback_worker_process(
        configs, messages, threading.Event(), fft_queue, demod_queue
    )

    assert not [item for item in messages.queue if item["type"] == "error"]
    return list(demod_queue.queue), clock, started


def test_playback_publishes_the_recording_in_order(monkeypatch, tmp_path):
    chunks, _clock, _started = _play(monkeypatch, tmp_path, 4, lambda _block: 0.0)

    assert [len(chunk["samples"]) for chunk in chunks] == [BLOCK] * 4
    assert np.array_equal(
        np.concatenate([chunk["samples"] for chunk in chunks]).real, np.arange(4 * BLOCK)
    )
    assert {chunk["center_freq"] for chunk in chunks} == {437.5e6}
    assert {chunk["sample_rate"] for chunk in chunks} == {SAMPLE_RATE}


def test_playback_gives_both_queues_the_same_chunk(monkeypatch, tmp_path):
    fft_queue = queue.Queue()

    chunks, _clock, _started = _play(
        monkeypatch, tmp_path, 3, lambda _block: 0.0, fft_queue=fft_queue
    )
    frames = list(fft_queue.queue)

    assert len(frames) == len(chunks) == 3
    assert all(frame["samples"] is chunk["samples"] for frame, chunk in zip(frames, chunks))
    assert np.array_equal(
        np.concatenate([chunk["samples"] for chunk in chunks]).real, np.arange(3 * BLOCK)
    )


def test_playback_keeps_real_time_when_blocks_take_time_to_process(monkeypatch, tmp_path):
    # Each block costs 20 ms of work, under a third of its 68 ms duration.
    _chunks, clock, started = _play(monkeypatch, tmp_path, 10, lambda _block: 0.02)

    # The last sleep is the pause before the worker reports that it has ended.
    playing = clock.now - started - clock.sleeps[-1]
    assert playing == pytest.approx(10 * BLOCK_SECONDS)


def test_playback_catches_up_after_a_short_delay(monkeypatch, tmp_path):
    # One block takes 0.2 s, about three block durations.
    _chunks, clock, started = _play(
        monkeypatch, tmp_path, 10, lambda block: 0.2 if block == 3 else 0.0
    )

    playing = clock.now - started - clock.sleeps[-1]
    assert playing == pytest.approx(10 * BLOCK_SECONDS)


def test_playback_does_not_burst_after_a_long_stall(monkeypatch, tmp_path):
    # One block stalls for two seconds, far more than playback may fall behind.
    chunks, _clock, _started = _play(
        monkeypatch, tmp_path, 10, lambda block: 2.0 if block == 3 else 0.0
    )

    published = [chunk["timestamp"] for chunk in chunks]
    gaps = np.diff(published)
    # The stalled block arrives late; every block after it, the first one included,
    # is published one block duration after the one before.
    assert gaps[1] == pytest.approx(BLOCK_SECONDS + 2.0)
    assert gaps[2:] == pytest.approx([BLOCK_SECONDS] * 7)
