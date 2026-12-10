import json
import queue
import threading
from types import SimpleNamespace

import numpy as np

from workers import sigmfplaybackworker as worker

SAMPLE_RATE = 15000
BLOCK = 1024  # 15 kS/s with a 1024-point FFT gives 1024-sample blocks


class ChunkSink:
    """IQ queue that reports itself full for chosen blocks and stops playback when done."""

    def __init__(self, stop_event, wanted, full_for=()):
        self.chunks = []
        self.stop_event = stop_event
        self.wanted = wanted
        self.full_for = set(full_for)
        self.offered = 0

    def full(self):
        # Asked once per block, so this counts the blocks the worker has read.
        self.offered += 1
        if self.offered >= self.wanted:
            self.stop_event.set()
        return self.offered in self.full_for

    def put_nowait(self, chunk):
        self.chunks.append(chunk)


class FftSink:
    """FFT queue that takes every block."""

    def __init__(self):
        self.chunks = []

    def full(self):
        return False

    def put_nowait(self, chunk):
        self.chunks.append(chunk)


def _play(monkeypatch, tmp_path, recorded_blocks, played_blocks, loop, full_for=(), fft=None):
    """Play a recording and return the chunks that reached the demodulator queue."""
    samples = np.arange(recorded_blocks * BLOCK, dtype=np.float32).astype(np.complex64)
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
    # Playback is paced with sleeps; the numbering does not depend on them.
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    # Leave the samples as recorded so a test can tell which block it was given.
    monkeypatch.setattr(worker, "remove_dc_offset", lambda block: block)
    monkeypatch.setattr(
        worker.psutil,
        "Process",
        lambda: SimpleNamespace(
            cpu_percent=lambda: 0.0,
            memory_info=lambda: SimpleNamespace(rss=0),
            memory_percent=lambda: 0.0,
        ),
    )
    configs, messages = queue.Queue(), queue.Queue()
    configs.put(
        {
            "sdr_id": "playback",
            "recording_path": str(tmp_path / "pass"),
            "fft_size": BLOCK,
            "loop_playback": loop,
        }
    )
    stop_event = threading.Event()
    sink = ChunkSink(stop_event, played_blocks, full_for)

    worker.sigmf_playback_worker_process(configs, messages, stop_event, fft, sink)

    assert not [item for item in messages.queue if item["type"] == "error"]
    return sink.chunks


def test_playback_numbers_its_chunks(monkeypatch, tmp_path):
    chunks = _play(monkeypatch, tmp_path, recorded_blocks=4, played_blocks=4, loop=False)

    assert [chunk["stream_chunk_id"] for chunk in chunks] == [0, 1, 2, 3]
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 1024, 2048, 3072]
    assert {chunk["stream_sample_count"] for chunk in chunks} == {BLOCK}


def test_block_dropped_for_a_full_queue_leaves_a_visible_gap(monkeypatch, tmp_path):
    chunks = _play(
        monkeypatch, tmp_path, recorded_blocks=5, played_blocks=5, loop=False, full_for=[3]
    )

    # The third block was read but not queued; its number and samples are skipped.
    assert [chunk["stream_chunk_id"] for chunk in chunks] == [0, 1, 3, 4]
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 1024, 3072, 4096]


def test_numbering_carries_on_when_the_recording_loops(monkeypatch, tmp_path):
    chunks = _play(monkeypatch, tmp_path, recorded_blocks=2, played_blocks=5, loop=True)

    assert [chunk["stream_chunk_id"] for chunk in chunks] == [0, 1, 2, 3, 4]
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 1024, 2048, 3072, 4096]
    # The samples themselves start again from the top of the file.
    assert [int(chunk["samples"][0].real) for chunk in chunks] == [0, 1024, 0, 1024, 0]


def test_fft_message_keeps_the_file_offset_when_the_recording_loops(monkeypatch, tmp_path):
    fft = FftSink()
    chunks = _play(monkeypatch, tmp_path, recorded_blocks=2, played_blocks=5, loop=True, fft=fft)

    # Both queues see the same chunk numbers.
    assert [chunk["stream_chunk_id"] for chunk in fft.chunks] == [0, 1, 2, 3, 4]
    # The waterfall follows the position in the file, which starts again on a loop.
    assert [chunk["stream_start_sample"] for chunk in fft.chunks] == [0, 1024, 0, 1024, 0]
    # The demodulators get an offset that only ever grows.
    assert [chunk["stream_start_sample"] for chunk in chunks] == [0, 1024, 2048, 3072, 4096]
