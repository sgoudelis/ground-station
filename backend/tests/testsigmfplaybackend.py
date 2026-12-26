"""The end of a SigMF recording: its last part, a seek to it and a file cut off mid-sample."""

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
    """Stands in for the time module: sleeping advances the clock instead of waiting.

    Playback still running after a minute on this clock is stopped, so that a recording
    which never plays fails its test instead of hanging it.
    """

    def __init__(self, stop_event):
        self.now = 1000.0
        self.give_up_at = self.now + 60.0
        self.stop_event = stop_event

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.now > self.give_up_at:
            self.stop_event.set()


def _recording(count, datatype="cf32_le"):
    """The bytes of a recording whose samples carry their own position as the I value."""
    position = np.arange(count)
    if datatype == "cf32_le":
        return position.astype(np.float32).astype(np.complex64).tobytes()
    return np.stack([position, np.zeros(count)], axis=1).astype("<i2").tobytes()


def _positions(chunks, datatype="cf32_le"):
    """The recording positions of the samples in the chunks, in the order they were played."""
    played = np.concatenate([chunk["samples"] for chunk in chunks]).real
    return played if datatype == "cf32_le" else np.round(played * 32768.0)


def _play(
    monkeypatch,
    tmp_path,
    data,
    datatype="cf32_le",
    loop=False,
    blocks=None,
    seek=None,
    captures=((0, 437.5e6),),
):
    """Play a recording with the real worker.

    `blocks` stops a looping playback at that many blocks. `seek` is (block, seconds): the
    seek is asked for while that block is being handled. `captures` is (first sample,
    frequency) for each stretch of the recording. Returns the chunks that reached
    the demodulators, the ones that reached the waterfall and the errors that were reported.
    """
    (tmp_path / "pass.sigmf-data").write_bytes(data)
    (tmp_path / "pass.sigmf-meta").write_text(
        json.dumps(
            {
                "global": {"core:sample_rate": SAMPLE_RATE, "core:datatype": datatype},
                "captures": [
                    {"core:sample_start": start, "core:frequency": frequency}
                    for start, frequency in captures
                ],
            }
        )
    )
    monkeypatch.setenv("GS_SIGMF_ALLOWED_DIRS", str(tmp_path))
    stop_event = threading.Event()
    monkeypatch.setattr(worker, "time", FakeClock(stop_event))
    monkeypatch.setattr(
        worker.psutil,
        "Process",
        lambda: SimpleNamespace(
            cpu_percent=lambda: 0.0,
            memory_info=lambda: SimpleNamespace(rss=0),
            memory_percent=lambda: 0.0,
        ),
    )
    configs, messages, fft_queue, demod_queue = (queue.Queue() for _ in range(4))
    handled = []

    def handle(block_samples):
        # The worker calls this once for each block, before it publishes the block.
        handled.append(1)
        if seek and len(handled) == seek[0]:
            configs.put({"seek_seconds": seek[1]})
        if len(handled) == blocks:
            stop_event.set()
        return block_samples

    monkeypatch.setattr(worker, "remove_dc_offset", handle)
    configs.put(
        {
            "sdr_id": "playback",
            "recording_path": str(tmp_path / "pass"),
            "fft_size": BLOCK,
            "loop_playback": loop,
        }
    )

    worker.sigmf_playback_worker_process(configs, messages, stop_event, fft_queue, demod_queue)

    errors = [item["message"] for item in messages.queue if item["type"] == "error"]
    return list(demod_queue.queue), list(fft_queue.queue), errors


def test_the_last_part_of_a_recording_is_played(monkeypatch, tmp_path):
    count = 2 * BLOCK + 500

    chunks, _frames, errors = _play(monkeypatch, tmp_path, _recording(count))

    assert not errors
    assert [len(chunk["samples"]) for chunk in chunks] == [BLOCK, BLOCK, 500]
    assert np.array_equal(_positions(chunks), np.arange(count))
    assert chunks[-1]["playback_elapsed_seconds"] == pytest.approx(count / SAMPLE_RATE)
    assert chunks[-1]["playback_remaining_seconds"] == pytest.approx(0.0)


def test_a_recording_shorter_than_one_block_is_played(monkeypatch, tmp_path):
    chunks, _frames, errors = _play(monkeypatch, tmp_path, _recording(300))

    assert not errors
    assert np.array_equal(_positions(chunks), np.arange(300))


def test_a_looping_recording_plays_its_last_part_before_it_starts_again(monkeypatch, tmp_path):
    chunks, frames, errors = _play(
        monkeypatch, tmp_path, _recording(BLOCK + 500), loop=True, blocks=4
    )

    assert not errors
    assert [frame["stream_start_sample"] for frame in frames] == [0, BLOCK, 0, BLOCK]
    assert [len(chunk["samples"]) for chunk in chunks] == [BLOCK, 500, BLOCK, 500]


@pytest.mark.parametrize("datatype, count, extra_bytes", [("cf32_le", 300, 3), ("ci16_le", 301, 1)])
def test_a_short_recording_cut_off_mid_sample_plays(
    monkeypatch, tmp_path, datatype, count, extra_bytes
):
    data = _recording(count, datatype) + b"\x01" * extra_bytes

    chunks, _frames, errors = _play(
        monkeypatch, tmp_path, data, datatype=datatype, loop=True, blocks=3
    )

    assert not errors
    assert [len(chunk["samples"]) for chunk in chunks] == [count] * 3
    assert np.array_equal(_positions(chunks[:1], datatype), np.arange(count))


def test_a_recording_cut_off_mid_sample_plays_up_to_its_last_whole_sample(monkeypatch, tmp_path):
    count = 2 * BLOCK + 100

    chunks, _frames, errors = _play(monkeypatch, tmp_path, _recording(count) + b"\x01" * 5)

    assert not errors
    assert [len(chunk["samples"]) for chunk in chunks] == [BLOCK, BLOCK, 100]
    assert np.array_equal(_positions(chunks), np.arange(count))


def test_a_seek_to_the_end_of_a_looping_recording_goes_on_from_the_start(monkeypatch, tmp_path):
    count = 4 * BLOCK
    total_seconds = count / SAMPLE_RATE

    chunks, frames, errors = _play(
        monkeypatch, tmp_path, _recording(count), loop=True, blocks=4, seek=(1, total_seconds)
    )

    assert not errors
    # The first block, the last sample of the recording, then the start again.
    assert [frame["stream_start_sample"] for frame in frames] == [0, count - 1, 0, BLOCK]
    assert [chunk["playback_elapsed_seconds"] for chunk in chunks] == pytest.approx(
        [BLOCK_SECONDS, total_seconds, BLOCK_SECONDS, 2 * BLOCK_SECONDS]
    )


def test_a_seek_to_the_end_without_looping_ends_playback(monkeypatch, tmp_path):
    count = 4 * BLOCK
    total_seconds = count / SAMPLE_RATE

    chunks, _frames, errors = _play(
        monkeypatch, tmp_path, _recording(count), seek=(1, total_seconds)
    )

    assert not errors
    assert [len(chunk["samples"]) for chunk in chunks] == [BLOCK, 1]
    assert chunks[-1]["playback_elapsed_seconds"] == pytest.approx(total_seconds)


LOW, HIGH = 145.8e6, 437.5e6


def _frequency_of_each_sample(chunks):
    """(recording position, frequency it was published with) for every sample played."""
    return [
        (int(position), chunk["center_freq"])
        for chunk in chunks
        for position in chunk["samples"].real
    ]


@pytest.mark.parametrize(
    "change_at",
    [
        # On the edge of a block, in the middle of one, on its last sample and on its second.
        3 * BLOCK,
        2500,
        3 * BLOCK - 1,
        3 * BLOCK + 1,
        # In the first block and in the last one.
        1,
        5 * BLOCK + 700,
    ],
)
def test_every_sample_is_published_with_the_frequency_of_its_capture(
    monkeypatch, tmp_path, change_at
):
    count = 6 * BLOCK
    captures = ((0, HIGH), (change_at, LOW))

    chunks, frames, errors = _play(monkeypatch, tmp_path, _recording(count), captures=captures)

    assert not errors
    expected = [(position, HIGH if position < change_at else LOW) for position in range(count)]
    assert _frequency_of_each_sample(chunks) == expected
    assert _frequency_of_each_sample(frames) == expected


def test_a_block_ends_where_the_next_capture_begins(monkeypatch, tmp_path):
    captures = ((0, HIGH), (2500, LOW), (2600, HIGH))

    chunks, frames, errors = _play(monkeypatch, tmp_path, _recording(4 * BLOCK), captures=captures)

    assert not errors
    sizes = [BLOCK, BLOCK, 2500 - 2 * BLOCK, 100, BLOCK, 4 * BLOCK - 2600 - BLOCK]
    assert [len(chunk["samples"]) for chunk in chunks] == sizes
    assert [chunk["center_freq"] for chunk in chunks] == [HIGH, HIGH, HIGH, LOW, HIGH, HIGH]
    # The blocks still follow each other without a gap, for both consumers.
    starts = [sum(sizes[:index]) for index in range(len(sizes))]
    assert [chunk["stream_start_sample"] for chunk in chunks] == starts
    assert [frame["stream_start_sample"] for frame in frames] == starts
    assert np.array_equal(_positions(chunks), np.arange(4 * BLOCK))


def test_a_looping_recording_starts_again_on_the_frequency_of_its_first_capture(
    monkeypatch, tmp_path
):
    captures = ((0, HIGH), (300, LOW))

    chunks, _frames, errors = _play(
        monkeypatch, tmp_path, _recording(BLOCK), loop=True, blocks=4, captures=captures
    )

    assert not errors
    assert [len(chunk["samples"]) for chunk in chunks] == [300, BLOCK - 300, 300, BLOCK - 300]
    assert [chunk["center_freq"] for chunk in chunks] == [HIGH, LOW, HIGH, LOW]


def test_a_seek_into_a_later_capture_is_played_on_its_frequency(monkeypatch, tmp_path):
    captures = ((0, HIGH), (2500, LOW), (5000, HIGH))
    # While the first block is handled, the seek goes to sample 3000.
    seek = (1, 3000 / SAMPLE_RATE)

    chunks, _frames, errors = _play(
        monkeypatch, tmp_path, _recording(6 * BLOCK), seek=seek, captures=captures
    )

    assert not errors
    played = _frequency_of_each_sample(chunks)[BLOCK:]
    assert played == [
        (position, LOW if position < 5000 else HIGH) for position in range(3000, 6 * BLOCK)
    ]


@pytest.mark.parametrize(
    ("starts", "position", "expected"),
    [
        ([0], 0, 1024),
        ([0, 3000], 0, 1024),
        ([0, 3000], 1976, 1024),
        ([0, 3000], 1977, 1023),
        ([0, 3000], 2999, 1),
        ([0, 3000], 3000, 1024),
        ([0, 3000, 3010], 2990, 10),
        ([0, 3010, 3000], 2990, 10),
        ([], 0, 1024),
    ],
)
def test_the_size_of_a_block_before_the_next_capture(starts, position, expected):
    captures = [{"core:sample_start": start} for start in starts]

    assert worker.samples_before_next_capture(captures, position, 1024) == expected


def test_a_capture_without_a_start_begins_the_recording():
    captures = [{"core:frequency": HIGH}, {"core:sample_start": None}, {"core:sample_start": 50}]

    assert worker.samples_before_next_capture(captures, 0, 1024) == 50
