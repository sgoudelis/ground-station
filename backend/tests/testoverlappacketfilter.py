"""OverlapPacketFilter: each packet once when decoder batches share samples."""

import pytest

from demodulators.dsp import OverlapPacketFilter


def _forwarded(packet_filter, batches):
    forwarded = []
    for batch in batches:
        packet_filter.start_batch()
        forwarded.append([packet for packet in batch if packet_filter.accept(packet)])
    return forwarded


def test_a_packet_in_the_overlap_is_forwarded_once():
    # Each batch shares half its samples with the next one.
    packet_filter = OverlapPacketFilter(overlap=500, step=1000)

    assert _forwarded(packet_filter, [[b"a", b"b"], [b"b", b"c"], [b"c"]]) == [
        [b"a", b"b"],
        [b"c"],
        [],
    ]


def test_a_packet_comes_through_again_once_no_batch_overlaps_it():
    packet_filter = OverlapPacketFilter(overlap=500, step=1000)

    assert _forwarded(packet_filter, [[b"a"], [], [b"a"]]) == [[b"a"], [], [b"a"]]


def test_a_repeat_inside_one_batch_is_kept():
    packet_filter = OverlapPacketFilter(overlap=500, step=1000)

    assert _forwarded(packet_filter, [[b"a", b"a"]]) == [[b"a", b"a"]]


def test_batches_overlapping_more_than_one_step_remember_each_earlier_batch():
    # 3 s kept from 5 s batches: a frame can be in three batches in a row, and the
    # middle batch can miss it.
    packet_filter = OverlapPacketFilter(overlap=3000, step=2000)

    assert _forwarded(packet_filter, [[b"a"], [b"a"], [b"a"], [], [], [b"a"]]) == [
        [b"a"],
        [],
        [],
        [],
        [],
        [b"a"],
    ]
    packet_filter = OverlapPacketFilter(overlap=3000, step=2000)
    assert _forwarded(packet_filter, [[b"a"], [], [b"a"]]) == [[b"a"], [], []]
    # Three earlier batches overlap, before three batches have run.
    packet_filter = OverlapPacketFilter(overlap=3000, step=1000)
    assert _forwarded(packet_filter, [[b"a"], [], [b"a"], [], [], [b"a"]]) == [
        [b"a"],
        [],
        [],
        [],
        [],
        [b"a"],
    ]


def test_a_dropped_packet_is_not_remembered():
    # A beacon that repeats the same packet in every batch is still forwarded once its
    # last forwarded copy is no longer in an overlapping batch.
    packet_filter = OverlapPacketFilter(overlap=500, step=1000)

    assert _forwarded(packet_filter, [[b"a"], [b"a"], [b"a"], [b"a"]]) == [[b"a"], [], [b"a"], []]
    packet_filter = OverlapPacketFilter(overlap=3000, step=2000)
    assert _forwarded(packet_filter, [[b"a"], [b"a"], [b"a"], [b"a"]]) == [[b"a"], [], [], [b"a"]]


def test_without_overlap_nothing_is_dropped():
    packet_filter = OverlapPacketFilter(overlap=0, step=1000)

    assert _forwarded(packet_filter, [[b"a"], [b"a"]]) == [[b"a"], [b"a"]]


def test_packets_are_compared_by_their_bytes():
    packet_filter = OverlapPacketFilter(overlap=500, step=1000)

    assert _forwarded(packet_filter, [[bytearray(b"a")], [b"a", [97]]]) == [[bytearray(b"a")], []]


@pytest.mark.parametrize("overlap, step", [(-1, 1000), (500, 0), (500, -1)])
def test_a_negative_overlap_or_a_step_below_one_sample_is_refused(overlap, step):
    with pytest.raises(ValueError):
        OverlapPacketFilter(overlap=overlap, step=step)
