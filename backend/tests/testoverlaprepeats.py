"""OverlapRepeats: a frame in the samples two batches share is forwarded once."""

import numpy as np
import pytest

from demodulators.dsp import OverlapRepeats

SHARED = np.zeros(500, dtype=np.complex64)
NOTHING_SHARED = SHARED[:0]


def _unexpected(samples):
    raise AssertionError("the shared samples were decoded")


def _yields(*payloads, calls=None):
    """A decode of the shared samples that yields these payloads."""

    def decode(samples):
        if calls is not None:
            calls.append(len(samples))
        return [(payload, None) for payload in payloads]

    return decode


def _batch(repeats, payloads, shared=SHARED, decode=_unexpected):
    packets = [(payload, None) for payload in payloads]
    return [packet[0] for packet in repeats.new_packets(packets, shared, decode)]


def test_a_frame_in_the_shared_samples_is_forwarded_once():
    repeats = OverlapRepeats()
    calls = []

    assert _batch(repeats, [b"a", b"b"], NOTHING_SHARED) == [b"a", b"b"]
    assert _batch(repeats, [b"b", b"c"], decode=_yields(b"b", calls=calls)) == [b"c"]
    # The shared samples were decoded once, and nothing else was.
    assert calls == [len(SHARED)]


def test_the_same_packet_sent_again_after_the_shared_samples_is_forwarded_again():
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"a"], NOTHING_SHARED) == [b"a"]
    # The previous batch decoded it, but the shared samples do not hold it.
    assert _batch(repeats, [b"a"], decode=_yields()) == [b"a"]


def test_a_frame_the_previous_batch_did_not_decode_is_forwarded():
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"a"], NOTHING_SHARED) == [b"a"]
    # A frame cut by the end of the previous batch decodes whole in this one.
    assert _batch(repeats, [b"b"]) == [b"b"]


def test_the_shared_samples_are_decoded_only_for_a_packet_the_previous_batch_had_too():
    repeats = OverlapRepeats()

    for payloads in ([b"a"], [b"b"], [b"c", b"d"], []):
        assert _batch(repeats, payloads) == payloads


def test_a_batch_that_shares_no_samples_keeps_every_packet():
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"a"], NOTHING_SHARED) == [b"a"]
    # The decoder dropped the samples it had kept, so nothing in this batch was decoded before.
    assert _batch(repeats, [b"a"], NOTHING_SHARED) == [b"a"]


def test_a_decode_of_the_shared_samples_that_yields_nothing_keeps_every_packet():
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"a", b"b"], NOTHING_SHARED) == [b"a", b"b"]
    # A decode that failed returns no packets.
    assert _batch(repeats, [b"a", b"b"], decode=_yields()) == [b"a", b"b"]


def test_each_packet_the_shared_samples_yield_accounts_for_one_repeat():
    repeats = OverlapRepeats()

    # The transmitter sends the same frame back to back.
    assert _batch(repeats, [b"a"] * 4, NOTHING_SHARED) == [b"a"] * 4
    assert _batch(repeats, [b"a"] * 5, decode=_yields(b"a", b"a")) == [b"a"] * 3


def test_no_more_repeats_are_dropped_than_the_previous_batch_decoded():
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"a"], NOTHING_SHARED) == [b"a"]
    # The previous batch decoded one of the two frames in the shared samples.
    assert _batch(repeats, [b"a", b"a"], decode=_yields(b"a", b"a")) == [b"a"]


def test_no_more_repeats_are_dropped_than_the_shared_samples_yield():
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"a", b"a"], NOTHING_SHARED) == [b"a", b"a"]
    assert _batch(repeats, [b"a", b"a"], decode=_yields(b"a")) == [b"a"]


def test_the_packets_kept_stay_in_the_order_they_were_decoded():
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"x", b"a"], NOTHING_SHARED) == [b"x", b"a"]
    # The shared samples come first in a batch, so the first of two equal packets is the repeat.
    assert _batch(repeats, [b"c", b"a", b"d", b"a", b"e"], decode=_yields(b"a")) == [
        b"c",
        b"d",
        b"a",
        b"e",
    ]


def test_a_repeat_counts_as_decoded_for_the_batch_after_it():
    repeats = OverlapRepeats()

    # Batches that keep more than they add share a frame three times in a row.
    assert _batch(repeats, [b"a"], NOTHING_SHARED) == [b"a"]
    assert _batch(repeats, [b"a"], decode=_yields(b"a")) == []
    assert _batch(repeats, [b"a"], decode=_yields(b"a")) == []
    # Once the frame has left the shared samples, the packet is new again.
    assert _batch(repeats, [b"a"], decode=_yields()) == [b"a"]


def test_only_the_previous_batch_is_remembered():
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"a"], NOTHING_SHARED) == [b"a"]
    assert _batch(repeats, []) == []
    assert _batch(repeats, [b"a"]) == [b"a"]


@pytest.mark.parametrize("kind", [bytearray, lambda payload: np.frombuffer(payload, np.uint8)])
def test_payloads_are_compared_as_bytes(kind):
    repeats = OverlapRepeats()

    assert _batch(repeats, [b"ab"], NOTHING_SHARED) == [b"ab"]
    kept = repeats.new_packets([(kind(b"ab"), "x")], SHARED, _yields(kind(b"ab")))

    assert kept == []


def test_a_packet_comes_back_as_it_was_given():
    repeats = OverlapRepeats()
    packet = (b"a", {"from": "N0CALL-1", "to": "CQ-0"})

    assert repeats.new_packets([packet], NOTHING_SHARED, _unexpected) == [packet]
