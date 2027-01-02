# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""The FM, AM and SSB channel filter is as wide as the VFO bandwidth asks, at every SDR rate.

The filters are applied as b and a, which is only accurate while the cutoff is not too
small a part of the rate the filter runs at. The demodulators keep the cutoff above that
by decimating first, not by widening the filter.
"""

import queue
import time

import numpy as np
import pytest
from scipy import signal

from demodulators.amdemodulator import AMDemodulator
from demodulators.dsp import (
    Decimator,
    FMFilterStart,
    IIRDecimator,
    anti_alias_taps,
    fold_free_taps,
    straight_channel_stop,
    straight_channel_taps,
)
from demodulators.fmdemodulator import FMDemodulator
from demodulators.fmstereodemodulator import FMStereoDemodulator
from demodulators.ssbdemodulator import SSBDemodulator
from demodulators.sstvdecoder import SSTVDecoder
from vfos.state import VFOManager

pytestmark = pytest.mark.unit

RATES = [250_000, 1_024_000, 2_048_000, 2_400_000, 8_000_000, 20_000_000, 61_440_000]
CENTRE = 100_000_000
VFO_OFFSET = 200_000


def am():
    return AMDemodulator(queue.Queue(), queue.Queue(), "channel", vfo_number=1)


def ssb():
    return SSBDemodulator(queue.Queue(), queue.Queue(), "channel", vfo_number=1, mode="usb")


def fm():
    return FMDemodulator(queue.Queue(), queue.Queue(), "channel", vfo_number=1)


def fm_stereo():
    return FMStereoDemodulator(queue.Queue(), queue.Queue(), "channel", vfo_number=1)


def sstv():
    # The decoder's IQ path, which needs none of the rest of it.
    decoder = SSTVDecoder.__new__(SSTVDecoder)
    decoder.audio_sample_rate = 44100
    decoder._reset_stream()
    return decoder


def gain(stages, sample_rate, frequencies):
    """Gain of the stages in a row at frequencies of the input, each stage at its own rate."""
    total = np.ones(len(frequencies))
    for (b, a), factor in stages:
        total *= np.abs(signal.freqz(b, a, worN=2 * np.pi * frequencies / sample_rate)[1])
        sample_rate /= factor
    return total


def edge(stages, sample_rate, asked):
    """Frequency where the stages are 3 dB down, looked for up to 20 times the asked cutoff."""
    frequencies = np.linspace(1.0, 20 * asked, 200_000)
    return frequencies[np.argmax(gain(stages, sample_rate, frequencies) < 10 ** (-3.0103 / 20))]


def least_rejection(stages, sample_rate, asked):
    """Least attenuation in dB of an input that the decimation folds onto the channel."""
    out_rate = sample_rate / np.prod([factor for _, factor in stages])
    worst = 0.0
    for multiple in range(1, int(sample_rate / 2 / out_rate) + 1):
        band = np.linspace(multiple * out_rate - asked, multiple * out_rate + asked, 200)
        worst = max(worst, gain(stages, sample_rate, band[band <= sample_rate / 2]).max())
    return -20 * np.log10(worst)


# Demodulator, VFO bandwidth, and the cutoff that bandwidth asks for.
CHANNELS = [
    pytest.param(am, 10_000, 10_000, id="am-10k"),
    pytest.param(am, 22_000, 22_000, id="am-22k"),
    pytest.param(ssb, 2_700, 2_700, id="ssb-2.7k"),
    pytest.param(ssb, 1_500, 1_500, id="ssb-1.5k"),
    pytest.param(fm, 12_500, 6_250, id="fm-12.5k"),
    pytest.param(fm, 25_000, 12_500, id="fm-25k"),
    pytest.param(fm, 2_000, 1_000, id="fm-2k"),
]


@pytest.mark.parametrize("sample_rate", RATES)
@pytest.mark.parametrize("make, bandwidth, asked", CHANNELS)
def test_the_channel_is_as_wide_as_the_bandwidth_asks_at_every_rate(
    make, bandwidth, asked, sample_rate
):
    stages, _ = make()._design_decimation_filter(sample_rate, bandwidth)

    assert edge(stages, sample_rate, asked) == pytest.approx(asked, rel=0.01)


@pytest.mark.parametrize("sample_rate", RATES)
@pytest.mark.parametrize("make, bandwidth, asked", CHANNELS)
def test_every_recursive_stage_is_accurate_as_b_and_a(make, bandwidth, asked, sample_rate):
    stages, _ = make()._design_decimation_filter(sample_rate, bandwidth)

    for (b, a), factor in stages:
        if len(a) > 1:
            # The same poles and zeros as second-order sections, which stay accurate.
            sections = signal.tf2sos(b, a)
            lowest = np.abs(np.angle(np.roots(a))).min() / np.pi  # Of Nyquist, about the cutoff.
            impulse = np.zeros(int(40 / lowest))
            impulse[0] = 1.0
            exact = signal.sosfilt(sections, impulse)
            assert np.max(np.abs(signal.lfilter(b, a, impulse) - exact)) < 1e-4 * np.max(exact)
        sample_rate /= factor


@pytest.mark.parametrize("sample_rate", RATES)
@pytest.mark.parametrize(
    "make, bandwidth", [pytest.param(am, 10_000, id="am"), pytest.param(ssb, 2_700, id="ssb")]
)
def test_am_and_ssb_reject_what_the_decimation_folds_onto_the_channel(make, bandwidth, sample_rate):
    stages, _ = make()._design_decimation_filter(sample_rate, bandwidth)

    assert least_rejection(stages, sample_rate, bandwidth) > 70


# Target rate 48 kS/s up to 19.2 kHz of bandwidth, then 2.5 times the bandwidth.
@pytest.mark.parametrize(
    "make, bandwidth, cutoff, target",
    [
        pytest.param(am, 10_000, 10_000, 48_000, id="am"),
        pytest.param(am, 22_000, 22_000, 55_000, id="am-wide"),
        pytest.param(am, 1_000, 2_500, 48_000, id="am-narrowest"),
        pytest.param(ssb, 2_700, 2_700, 48_000, id="ssb"),
        pytest.param(ssb, 1_000, 1_500, 48_000, id="ssb-narrowest"),
    ],
)
def test_am_and_ssb_decimate_first_from_six_times_the_target_rate(make, bandwidth, cutoff, target):
    below, total_below = make()._design_decimation_filter(6 * target - 1, bandwidth)
    at, total_at = make()._design_decimation_filter(6 * target, bandwidth)
    high, total_high = make()._design_decimation_filter(20_000_000, bandwidth)

    # Below it the channel filter is the only stage, as before.
    assert [factor for _, factor in below] == [5]
    assert total_below == 5
    assert edge(below, 6 * target - 1, cutoff) == pytest.approx(cutoff, rel=0.01)
    # From there up an FIR stage brings the rate down to 3 to 4.5 times the target.
    assert [factor for _, factor in at] == [2, 3]
    assert total_at == 6
    first = int(20_000_000 / (3 * target))
    (taps, a), _ = high[0]
    assert [factor for _, factor in high] == [first, 3]
    assert total_high == 3 * first
    np.testing.assert_array_equal(a, [1.0])
    np.testing.assert_array_equal(taps, anti_alias_taps(20_000_000, first, cutoff))
    assert len(high[1][0][1]) == 7  # The 6th-order channel filter.


@pytest.mark.parametrize("make", [am, ssb])
def test_am_and_ssb_keep_their_limits_for_rates_and_bandwidths_out_of_range(make):
    # Slower than the target rate: no decimation, and the cutoff stays under Nyquist.
    slow, total = make()._design_decimation_filter(40_000, 22_000)
    assert [factor for _, factor in slow] == [1]
    assert total == 1
    assert edge(slow, 40_000, 9_000) == pytest.approx(0.45 * 20_000, rel=0.01)
    # A megahertz of bandwidth puts the 22 kHz cutoff below 0.01 of the channel stage's
    # Nyquist rate of 5 MHz, and the filter is widened to stay accurate.
    wide, _ = make()._design_decimation_filter(20_000_000, 1_000_000)
    assert [factor for _, factor in wide] == [2, 4]
    assert edge(wide, 20_000_000, 50_000) == pytest.approx(0.01 * 5_000_000, rel=0.01)


def test_fm_keeps_a_limit_where_its_channel_filter_stays_accurate():
    # The channel filter runs at 200 kS/s here: 50 Hz asked, 0.001 of its 100 kHz Nyquist given.
    stages, decimation = fm()._design_decimation_filter(2_000_000, 100)

    assert decimation == 10
    assert edge(stages, 2_000_000, 100) == pytest.approx(100, rel=0.01)


def test_fm_stereo_keeps_its_narrowest_channel():
    stages, _ = fm_stereo()._design_decimation_filter(2_400_000, 1_000)

    assert edge(stages, 2_400_000, 1_500) == pytest.approx(1_500, rel=0.01)


# Demodulator and VFO bandwidth. Below 50 kHz the channel filter is the 4th-order one.
NARROW_FM_CHANNELS = [
    pytest.param(fm, 12_500, id="fm-12.5k"),
    pytest.param(fm, 25_000, id="fm-25k"),
    pytest.param(fm, 49_000, id="fm-49k"),
    pytest.param(sstv, 12_500, id="sstv-12.5k"),
]
# From 50 kHz up it has a straight phase.
WIDE_FM_CHANNELS = [
    pytest.param(fm, 50_000, id="fm-50k"),
    pytest.param(fm, 150_000, id="fm-150k"),
    pytest.param(fm, 200_000, id="fm-200k"),
    pytest.param(fm_stereo, 200_000, id="fm-stereo-200k"),
]
FM_CHANNELS = NARROW_FM_CHANNELS + WIDE_FM_CHANNELS
# Below 2.2 MS/s one stage decimates, from there up two.
DECIMATED_RATES = [1_024_000, 2_048_000, 2_200_000, 2_400_000, 8_000_000, 20_000_000, 61_440_000]


def planned(sample_rate, bandwidth):
    """The decimation factors, the rate after them and the channel edge, as the design has them."""
    total = int(sample_rate / max(200e3, 1.25 * bandwidth))
    factors = [total] if total <= 10 else [5, total // 5]
    rate = sample_rate / np.prod(factors)
    return factors, rate, min(bandwidth / 2, 0.4 * rate)


def assert_fir_stages_decimate(stages, decimation, sample_rate, factors, cutoff, kept):
    assert decimation == np.prod(factors)
    assert [factor for _, factor in stages] == factors + [1]
    for (taps, one), factor in stages[:-1]:
        np.testing.assert_array_equal(one, [1.0])
        expected = fold_free_taps(sample_rate, factor, cutoff, kept)
        assert len(taps) == len(expected)
        np.testing.assert_allclose(taps, expected, atol=1e-12)
        sample_rate /= factor


@pytest.mark.parametrize("sample_rate", DECIMATED_RATES)
@pytest.mark.parametrize("make, bandwidth", NARROW_FM_CHANNELS)
def test_fm_decimates_through_fir_stages_and_filters_the_channel_last(make, bandwidth, sample_rate):
    stages, decimation = make()._design_decimation_filter(sample_rate, bandwidth)
    factors, rate, cutoff = planned(sample_rate, bandwidth)

    # Cover the skirt of the 4th-order filter as well as its passband.
    kept = min(10 * cutoff, rate / 2)
    assert_fir_stages_decimate(stages, decimation, sample_rate, factors, cutoff, kept)
    (b, a), _ = stages[-1]
    expected_b, expected_a = signal.butter(4, cutoff / (rate / 2), btype="low")
    np.testing.assert_allclose(b, expected_b, rtol=1e-9)
    np.testing.assert_allclose(a, expected_a, rtol=1e-9)


@pytest.mark.parametrize("sample_rate", DECIMATED_RATES)
@pytest.mark.parametrize("make, bandwidth", WIDE_FM_CHANNELS)
def test_a_wide_fm_channel_is_filtered_last_with_a_straight_phase(make, bandwidth, sample_rate):
    stages, decimation = make()._design_decimation_filter(sample_rate, bandwidth)
    factors, rate, cutoff = planned(sample_rate, bandwidth)

    # The stages keep free of folds all that the channel filter lets through.
    kept = min(1.25 * cutoff, 0.49 * rate)
    assert_fir_stages_decimate(stages, decimation, sample_rate, factors, cutoff, kept)
    (taps, one), _ = stages[-1]
    np.testing.assert_array_equal(one, [1.0])
    np.testing.assert_allclose(taps, straight_channel_taps(rate, cutoff), atol=1e-12)
    # The same taps read from either end: every frequency is delayed alike.
    np.testing.assert_array_equal(taps, taps[::-1])
    # The channel passes as it is, and 1.25 times its edge away the rest is gone.
    inside = gain(stages, sample_rate, np.linspace(0, bandwidth / 2, 200))
    assert np.max(np.abs(20 * np.log10(inside))) < 0.02
    outside = gain(stages, sample_rate, np.linspace(1.25 * bandwidth / 2, rate / 2, 200))
    assert -20 * np.log10(outside.max()) > 67


@pytest.mark.parametrize(
    "sample_rate, bandwidth, decimation",
    [
        (1_024_000, 200_000, 4),
        (2_048_000, 200_000, 8),
        (2_400_000, 200_000, 9),
        (8_000_000, 200_000, 30),
        (20_000_000, 200_000, 80),
        # 160 kHz and less fit the 200 kS/s that every narrower channel gets.
        (1_024_000, 160_000, 5),
        (1_024_000, 150_000, 5),
        (8_000_000, 150_000, 40),
        (1_024_000, 12_500, 5),
    ],
)
def test_a_broadcast_channel_gets_a_rate_of_1_25_times_its_width(
    sample_rate, bandwidth, decimation
):
    assert fm()._design_decimation_filter(sample_rate, bandwidth)[1] == decimation
    assert fm_stereo()._design_decimation_filter(sample_rate, bandwidth)[1] == decimation


def test_the_straight_phase_starts_at_50_khz():
    (_, below), _ = fm()._design_decimation_filter(2_400_000, 49_999)[0][-1]
    (_, at), _ = fm()._design_decimation_filter(2_400_000, 50_000)[0][-1]

    assert len(below) == 5  # The 4th-order channel filter.
    np.testing.assert_array_equal(at, [1.0])


@pytest.mark.parametrize(
    "rate, edge, count, stop",
    [
        (256_000, 100_000, 47, 125_000),
        (200_000, 25_000, 141, 31_250),
        # 1.25 times the edge is past half the rate here, so the filter stops at 0.49 of it.
        (250_000, 100_000, 51, 122_500),
    ],
)
def test_the_straight_channel_filter_passes_to_its_edge_and_is_70_db_down_at_its_stop(
    rate, edge, count, stop
):
    taps = straight_channel_taps(rate, edge)
    frequencies = np.linspace(0, rate / 2, 20_001)
    shape = 20 * np.log10(np.abs(signal.freqz(taps, 1, worN=frequencies, fs=rate)[1]) + 1e-300)

    assert len(taps) == count
    np.testing.assert_array_equal(taps, taps[::-1])
    assert np.max(np.abs(shape[frequencies <= edge])) < 0.005
    assert np.max(shape[frequencies >= stop]) < -69
    # Just inside the stop it is not there yet: the filter is no longer than it has to be.
    assert np.max(shape[frequencies >= edge + 0.8 * (stop - edge)]) > -60


@pytest.mark.parametrize("sample_rate", DECIMATED_RATES)
@pytest.mark.parametrize("make, bandwidth", FM_CHANNELS)
def test_fm_rejects_whatever_its_decimation_folds_onto_the_channel(make, bandwidth, sample_rate):
    stages, decimation = make()._design_decimation_filter(sample_rate, bandwidth)
    rate = sample_rate / decimation
    cutoff = min(bandwidth / 2, 0.4 * rate)
    # The Butterworth rolls off all the way to Nyquist. Count folds into its skirt too.
    reach = rate / 2 if bandwidth < 50_000 else min(1.25 * cutoff, 0.49 * rate)

    # The 4th-order stages that were here before gave as little as 4 dB.
    assert least_rejection(stages, sample_rate, reach) > 75
    # And the FIR stages pass the channel as it is.
    passed = gain(stages[:-1], sample_rate, np.linspace(0, cutoff, 200))
    assert np.max(np.abs(20 * np.log10(passed))) < 0.01


@pytest.mark.parametrize("sample_rate", DECIMATED_RATES)
@pytest.mark.parametrize("make, bandwidth", WIDE_FM_CHANNELS)
def test_what_is_past_the_stop_of_a_wide_fm_channel_is_gone_wherever_it_lands(
    make, bandwidth, sample_rate
):
    stages, decimation = make()._design_decimation_filter(sample_rate, bandwidth)
    # 1.25 times the channel edge, or 0.49 of the rate where that is less, as at 20 MS/s.
    stop = min(1.25 * bandwidth / 2, 0.49 * sample_rate / decimation)

    outside = gain(stages, sample_rate, np.linspace(stop, sample_rate / 2, 200_000))
    assert -20 * np.log10(outside.max()) > 67


def test_the_fold_free_filter_is_the_anti_alias_filter_when_nothing_more_is_kept():
    np.testing.assert_array_equal(
        fold_free_taps(2_048_000, 8, 100_000, 100_000), anti_alias_taps(2_048_000, 8, 100_000)
    )


def test_the_fold_free_filter_keeps_folds_off_more_than_it_passes():
    # To 256 kS/s: passes 100 kHz, and nothing may fold onto 125 kHz and less.
    taps = fold_free_taps(1_024_000, 4, 100_000, 125_000)
    frequencies = np.linspace(0, 512_000, 20_001)
    shape = 20 * np.log10(np.abs(signal.freqz(taps, 1, worN=frequencies, fs=1_024_000)[1]))

    assert len(taps) == 167
    assert np.max(np.abs(shape[frequencies <= 100_000])) < 0.01
    # What folds onto 125 kHz and less starts at 256 - 125 = 131 kHz.
    assert np.max(shape[frequencies >= 131_000]) < -78
    # Just before that it is not there yet: the filter is no longer than it has to be.
    assert np.max(shape[frequencies >= 125_000]) > -60


@pytest.mark.parametrize(
    "rate, edge, stop",
    [
        (256_000, 100_000, 125_000),
        (200_000, 25_000, 31_250),
        # 1.25 times the edge is past half the rate here.
        (250_000, 100_000, 122_500),
    ],
)
def test_the_straight_channel_filter_stops_at_1_25_times_its_edge_or_0_49_of_the_rate(
    rate, edge, stop
):
    assert straight_channel_stop(rate, edge) == pytest.approx(stop)


# Too slow to be decimated and too slow for 1.25 times the channel's width.
@pytest.mark.parametrize("sample_rate", [220_000, 240_000])
def test_a_wide_fm_channel_is_held_to_0_4_of_a_rate_that_cannot_hold_it(sample_rate):
    stages, decimation = fm()._design_decimation_filter(sample_rate, 200_000)
    limit = 0.4 * sample_rate

    assert decimation == 1
    np.testing.assert_allclose(stages[-1][0][0], straight_channel_taps(sample_rate, limit))
    assert limit < edge(stages, sample_rate, limit) < 1.25 * limit


@pytest.mark.parametrize("sample_rate", [250_000, 1_024_000, 2_048_000, 20_000_000])
def test_a_200_khz_fm_channel_is_passed_whole_where_the_rate_holds_it(sample_rate):
    stages, _ = fm()._design_decimation_filter(sample_rate, 200_000)

    assert 100_000 < edge(stages, sample_rate, 100_000) < 125_000


# Below 400 kS/s nothing is decimated, also below the 200 kS/s that FM decimates to.
@pytest.mark.parametrize("sample_rate", [150_000, 250_000])
def test_without_decimation_fm_has_the_channel_filter_alone(sample_rate):
    stages, decimation = fm()._design_decimation_filter(sample_rate, 12_500)

    assert decimation == 1
    assert [factor for _, factor in stages] == [1]
    assert len(stages[0][0][1]) == 5  # The 4th-order channel filter.


def test_the_filter_start_counts_outputs_across_short_chunks():
    # Two FIRs span 6 + 3 * 4 = 18 input samples of history. After decimation
    # by six, outputs 3 and 4 give the first reliable phase difference.
    stages = [((np.ones(7), [1]), 3), ((np.ones(5), [1]), 2)]
    start = FMFilterStart(stages)
    assert [start.take(n) for n in (1, 0, 2, 5, 2)] == [1, 0, 2, 1, 0]


def test_the_filter_start_rounds_up_and_leaves_an_iir_alone():
    stages = [((np.ones(8), [1]), 3), (signal.butter(4, 0.1), 1)]
    assert FMFilterStart(stages).take(20) == 4
    assert FMFilterStart(stages[1:]).take(20) == 0


def test_each_fm_stage_runs_through_the_decimator_for_its_kind():
    for make in (fm, fm_stereo):
        demodulator = make()
        demodulator._set_up_decimation(2_400_000, 12_500)
        assert [type(stage) for stage in demodulator.decimators] == [
            Decimator,
            Decimator,
            IIRDecimator,
        ]

    decoder = sstv()
    decoder._process_iq_audio(np.ones(1000, complex), 2_400_000, 12_500, 0)
    assert [type(stage) for stage in decoder._decimators] == [Decimator, Decimator, IIRDecimator]


def channel_beside_a_neighbour(sample_rate, count, distance, level):
    """A carrier at -40 dBFS in the VFO channel and one at ``level`` dBFS ``distance`` Hz above it."""
    times = np.arange(count) / sample_rate
    wanted = 0.01 * np.exp(2j * np.pi * (VFO_OFFSET + 500) * times)
    neighbour = 10 ** (level / 20) * np.exp(2j * np.pi * (VFO_OFFSET + distance) * times)
    return (wanted + neighbour).astype(np.complex64)


# The neighbour is outside the bandwidth the VFO asks for and inside the filter that the
# old limit gave at 20 MS/s: 100 kHz for AM and SSB, 20 kHz for FM.
@pytest.mark.parametrize(
    "demodulator_class, modulation, bandwidth, distance, level, kwargs, sample_rate",
    [
        pytest.param(AMDemodulator, "am", 10_000, 30_000, -10, {}, 20_000_000, id="am"),
        pytest.param(
            SSBDemodulator, "usb", 2_700, 30_000, -10, {"mode": "usb"}, 20_000_000, id="ssb"
        ),
        pytest.param(FMDemodulator, "fm", 12_500, 19_000, -10, {}, 20_000_000, id="fm"),
        # A fifth of the SDR rate away, where FM's first stage folds it onto the channel.
        pytest.param(
            FMDemodulator, "fm", 12_500, 4_000_000, 0, {}, 20_000_000, id="fm-first-stage"
        ),
        pytest.param(
            FMStereoDemodulator,
            "fm_stereo",
            200_000,
            4_000_000,
            0,
            {},
            20_000_000,
            id="fm-stereo-first-stage",
        ),
        # 200 kHz away, where the last decimation folds it onto the centre of the channel.
        pytest.param(
            FMDemodulator, "fm", 200_000, 200_000, 0, {}, 20_000_000, id="fm-200k-last-stage"
        ),
        pytest.param(
            FMStereoDemodulator,
            "fm_stereo",
            200_000,
            200_000,
            0,
            {},
            2_048_000,
            id="fm-stereo-200k-one-stage",
        ),
    ],
)
def test_the_running_demodulator_reads_only_its_channel(
    demodulator_class, modulation, bandwidth, distance, level, kwargs, sample_rate
):
    count = 2 * (sample_rate // 10)  # Two chunks of 0.1 s, about what a receiver sends.
    chunks = np.split(channel_beside_a_neighbour(sample_rate, count, distance, level), 2)
    session_id = f"channel-filter-{modulation}"
    manager = VFOManager()
    manager.update_vfo_state(
        session_id,
        1,
        center_freq=CENTRE + VFO_OFFSET,
        bandwidth=bandwidth,
        modulation=modulation,
        active=True,
        squelch=-150,
    )
    iq_queue: queue.Queue = queue.Queue()
    demodulator = demodulator_class(iq_queue, queue.Queue(), session_id, vfo_number=1, **kwargs)
    demodulator.power_update_rate = 1e9  # Report the power of every chunk.
    try:
        demodulator.start()
        for chunk in chunks:
            iq_queue.put({"samples": chunk, "center_freq": CENTRE, "sample_rate": sample_rate})
        deadline = time.monotonic() + 30
        while demodulator.stats["iq_chunks_in"] < len(chunks) and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.5)  # Let the last chunk finish.
    finally:
        demodulator.stop()
        demodulator.join(timeout=5)
        manager._session_vfo_states.pop(session_id, None)

    assert demodulator.stats["errors"] == 0
    # The carrier in the channel, without the neighbour 30 or 40 dB above it.
    assert demodulator.last_rf_power_db == pytest.approx(-40.0, abs=1.0)
