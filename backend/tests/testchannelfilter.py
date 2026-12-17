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
from demodulators.dsp import anti_alias_taps
from demodulators.fmdemodulator import FMDemodulator
from demodulators.ssbdemodulator import SSBDemodulator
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


def test_fm_keeps_a_limit_where_its_filters_stay_accurate():
    # One stage at 2 MS/s: 500 Hz asked, 0.001 of the 1 MHz Nyquist rate given.
    single, _ = fm()._design_decimation_filter(2_000_000, 1_000)
    assert len(single) == 1
    assert edge(single, 2_000_000, 1_000) == pytest.approx(1_000, rel=0.01)
    # Two stages at 20 MS/s: 1 kHz asked, 0.001 of the second stage's 2 MHz given.
    staged, _ = fm()._design_decimation_filter(20_000_000, 2_000)
    assert len(staged) == 2
    assert edge(staged, 20_000_000, 2_000) == pytest.approx(2_000, rel=0.01)


def channel_beside_a_neighbour(sample_rate, count, distance):
    """A carrier at -40 dBFS in the VFO channel and one at -10 dBFS ``distance`` Hz above it."""
    times = np.arange(count) / sample_rate
    wanted = 0.01 * np.exp(2j * np.pi * (VFO_OFFSET + 500) * times)
    neighbour = 10 ** (-10 / 20) * np.exp(2j * np.pi * (VFO_OFFSET + distance) * times)
    return (wanted + neighbour).astype(np.complex64)


# The neighbour is outside the bandwidth the VFO asks for and inside the filter that the
# old limit gave at 20 MS/s: 100 kHz for AM and SSB, 20 kHz for FM.
@pytest.mark.parametrize(
    "demodulator_class, modulation, bandwidth, distance, kwargs",
    [
        pytest.param(AMDemodulator, "am", 10_000, 30_000, {}, id="am"),
        pytest.param(SSBDemodulator, "usb", 2_700, 30_000, {"mode": "usb"}, id="ssb"),
        pytest.param(FMDemodulator, "fm", 12_500, 19_000, {}, id="fm"),
    ],
)
def test_the_running_demodulator_reads_only_its_channel_at_a_high_rate(
    demodulator_class, modulation, bandwidth, distance, kwargs
):
    sample_rate = 20_000_000
    count = 2 * (sample_rate // 10)  # Two chunks of 0.1 s, about what a receiver sends.
    chunks = np.split(channel_beside_a_neighbour(sample_rate, count, distance), 2)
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
    # The carrier in the channel, without the neighbour 30 dB above it.
    assert demodulator.last_rf_power_db == pytest.approx(-40.0, abs=1.0)
