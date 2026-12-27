"""A broadcast FM station comes through the channel filter with nothing added under it.

The multiplex of a station has gaps where nothing is sent: above the audio and below
the pilot, and above the stereo band. A channel filter that cuts into the station, or
that delays its outer parts by another time than its middle, fills those gaps with
noise that follows the programme. It is heard as hiss under the audio.
"""

import queue
import time

import numpy as np
import pytest
from scipy import signal

from demodulators.fmdemodulator import FMDemodulator
from demodulators.fmstereodemodulator import FMStereoDemodulator
from vfos.state import VFOManager

pytestmark = pytest.mark.unit

CENTRE = 100_000_000
FULL_DEVIATION_HZ = 75e3
BASE_RATE = 256_000
SECONDS = 1.6


def station(sample_rate):
    """A station at full modulation: left and right differ, noise up to 15 kHz, and the pilot."""
    generator = np.random.default_rng(11)
    count = int(BASE_RATE * SECONDS)
    low_pass = signal.firwin(1281, 15e3, fs=BASE_RATE, window=("kaiser", 8.0))
    loud = 0.4 * np.sqrt(BASE_RATE / 30e3)
    left, right = (
        signal.lfilter(low_pass, 1, np.clip(loud * generator.standard_normal(count), -0.85, 0.85))
        for _ in range(2)
    )
    times = np.arange(count) / BASE_RATE
    stereo = (left - right) / 2 * np.sin(2 * np.pi * 38e3 * times)
    multiplex = 0.9 * ((left + right) / 2 + stereo) + 0.1 * np.sin(2 * np.pi * 19e3 * times)
    multiplex = signal.resample_poly(multiplex, sample_rate // 1000, BASE_RATE // 1000)
    phase = 2 * np.pi * FULL_DEVIATION_HZ * np.cumsum(multiplex) / sample_rate
    return np.exp(1j * phase).astype(np.complex64)


def received_multiplex(monkeypatch, demodulator_class, modulation, sample_rate, bandwidth):
    """Run the demodulator thread on the station. Returns what its detector gave and the rate."""
    detected = []
    detect = demodulator_class._fm_demodulate

    def keep(self, samples):
        out = detect(self, samples)
        detected.append(np.array(out, dtype=np.float64))
        return out

    monkeypatch.setattr(demodulator_class, "_fm_demodulate", keep)
    session_id = f"broadcast-channel-{modulation}-{sample_rate}-{bandwidth}"
    manager = VFOManager()
    manager.update_vfo_state(
        session_id,
        1,
        center_freq=CENTRE,
        bandwidth=bandwidth,
        modulation=modulation,
        active=True,
        squelch=-150,
    )
    iq_queue: queue.Queue = queue.Queue()
    demodulator = demodulator_class(iq_queue, queue.Queue(), session_id, vfo_number=1)
    chunks = np.array_split(station(sample_rate), int(SECONDS * 10))
    try:
        demodulator.start()
        for chunk in chunks:
            iq_queue.put({"samples": chunk, "center_freq": CENTRE, "sample_rate": sample_rate})
        deadline = time.monotonic() + 60
        while demodulator.stats["iq_chunks_in"] < len(chunks) and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.5)  # Let the last chunk finish.
    finally:
        demodulator.stop()
        demodulator.join(timeout=5)
        manager._session_vfo_states.pop(session_id, None)

    assert demodulator.stats["errors"] == 0
    rate = sample_rate / demodulator.decimation_filter[1]
    # Radians a sample, scaled so that the full deviation is 1.
    return np.concatenate(detected) * rate / (2 * np.pi * FULL_DEVIATION_HZ), rate


def level_in_gap(multiplex, rate, low, high):
    """Mean level between two frequencies of the multiplex, in dB/Hz against full deviation."""
    frequencies, density = signal.welch(multiplex[int(0.3 * rate) :], rate, nperseg=8192)
    return 10 * np.log10(np.mean(density[(frequencies >= low) & (frequencies <= high)]))


RECEIVERS = [
    pytest.param(FMStereoDemodulator, "fm_stereo", id="fm-stereo"),
    pytest.param(FMDemodulator, "fm", id="fm"),
]


# 1.024 MS/s is decimated in one stage and 2.4 MS/s in two when the channel is 150 kHz.
@pytest.mark.parametrize("sample_rate", [1_024_000, 2_400_000])
@pytest.mark.parametrize("demodulator_class, modulation", RECEIVERS)
def test_a_200_khz_channel_adds_nothing_under_a_station(
    monkeypatch, demodulator_class, modulation, sample_rate
):
    multiplex, rate = received_multiplex(
        monkeypatch, demodulator_class, modulation, sample_rate, 200_000
    )

    # A filter that bent the phase at the channel edge left -99 to -109 dB/Hz here.
    assert level_in_gap(multiplex, rate, 16.5e3, 18.3e3) < -130
    assert level_in_gap(multiplex, rate, 54e3, 56e3) < -110


@pytest.mark.parametrize("sample_rate", [1_024_000, 2_400_000])
@pytest.mark.parametrize("demodulator_class, modulation", RECEIVERS)
def test_a_150_khz_channel_adds_little_under_a_station(
    monkeypatch, demodulator_class, modulation, sample_rate
):
    multiplex, rate = received_multiplex(
        monkeypatch, demodulator_class, modulation, sample_rate, 150_000
    )

    # It cuts into the station, so more is left than at 200 kHz. It was -96 to -102 dB/Hz.
    assert level_in_gap(multiplex, rate, 16.5e3, 18.3e3) < -115


@pytest.mark.parametrize("demodulator_class, modulation", RECEIVERS)
def test_a_station_gets_a_rate_that_holds_its_200_khz(monkeypatch, demodulator_class, modulation):
    _, rate = received_multiplex(monkeypatch, demodulator_class, modulation, 1_024_000, 200_000)

    assert rate == 256_000
