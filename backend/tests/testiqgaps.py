"""Samples a source drops before the broadcaster are flagged to decoders."""

import queue

import numpy as np
import pytest

from pipeline.streaming.iqbroadcaster import IQBroadcaster

pytestmark = pytest.mark.unit

CHUNK = 1000


def _chunk(start, count=CHUNK):
    message = {
        "samples": np.zeros(count, dtype=np.complex64),
        "sample_rate": 2_400_000,
        "center_freq": 1_090_000_000,
    }
    if start is not None:
        message["stream_start_sample"] = start
        message["stream_sample_count"] = count
    return message


def _broadcast(messages):
    source: queue.Queue = queue.Queue()
    broadcaster = IQBroadcaster(source, "gap-test")
    received = broadcaster.subscribe("decoder:test", maxsize=len(messages) + 1)
    broadcaster.start()
    try:
        for message in messages:
            source.put(message)
        out = [received.get(timeout=5) for _ in messages]
    finally:
        broadcaster.stop()
        broadcaster.join(timeout=5)
    return out, broadcaster.stats


def test_chunk_dropped_by_the_source_flags_the_next_one():
    # The source's queue was full for the chunk at 2 * CHUNK, so it never arrives.
    out, stats = _broadcast([_chunk(0), _chunk(CHUNK), _chunk(3 * CHUNK), _chunk(4 * CHUNK)])

    # The sequence is numbered by the broadcaster, so it has no gap...
    assert [message["iq_sequence"] for message in out] == [1, 2, 3, 4]
    # ...and only the chunk after the hole carries the flag.
    assert [bool(message.get("discontinuity")) for message in out] == [False, False, True, False]
    assert stats["stream_discontinuities"] == 1


def test_continuous_chunks_of_any_length_are_not_flagged():
    out, stats = _broadcast([_chunk(0, 300), _chunk(300), _chunk(1300, 7)])

    assert not any(message.get("discontinuity") for message in out)
    assert stats["stream_discontinuities"] == 0


def test_chunks_without_stream_numbers_are_not_flagged():
    # Playback messages carry no stream_start_sample.
    out, stats = _broadcast([_chunk(None), _chunk(None), _chunk(5 * CHUNK), _chunk(None)])

    assert not any(message.get("discontinuity") for message in out)
    assert stats["stream_discontinuities"] == 0


@pytest.mark.parametrize(
    "start, marker",
    [
        (CHUNK, "stream_discontinuity"),
        (None, "stream_discontinuity"),
        (CHUNK + 100, "stream_discontinuity"),
        (CHUNK, "discontinuity"),
    ],
    ids=["unknown-loss", "unnumbered-source", "measured-loss", "decoder-marker"],
)
def test_source_gap_markers_reach_decoders_and_are_counted_once(start, marker):
    after_gap = _chunk(start)
    after_gap[marker] = True
    after_gap["stream_lost_samples"] = 0 if start in (None, CHUNK) else 100
    next_start = None if start is None else start + CHUNK

    out, stats = _broadcast([_chunk(0), after_gap, _chunk(next_start)])

    # Sequence numbers are continuous even when the device cannot quantify a hole.
    assert [message["iq_sequence"] for message in out] == [1, 2, 3]
    assert [bool(message.get("discontinuity")) for message in out] == [False, True, False]
    assert out[1][marker] is True
    assert out[1]["stream_lost_samples"] == after_gap["stream_lost_samples"]
    # An index jump and a marker describe the same gap, not two events.
    assert stats["stream_discontinuities"] == 1
