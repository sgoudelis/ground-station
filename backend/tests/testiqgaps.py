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
