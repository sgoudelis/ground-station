"""The audio level of the FM stereo demodulator.

A broadcast station is as loud at every sample rate, its loudest audio comes out as it
was sent, and only what goes beyond that is held back.
"""

import queue
import time

import numpy as np
import pytest

from demodulators.fmstereodemodulator import FMStereoDemodulator
from vfos.state import VFOManager

pytestmark = pytest.mark.unit

AUDIO_RATE = 44100
# Low enough that the de-emphasis leaves it alone, whatever its time constant.
TONE_HZ = 100.0
PILOT_HZ = 19000.0
PILOT_SHARE = 0.1
FULL_DEVIATION_HZ = 75e3
# The audio is resampled a chunk at a time. A chunk this long comes out as a whole number
# of audio samples at each rate below, so the joins between chunks stay out of it.
CHUNK_SECONDS = 0.03
CENTER = 100_000_000
# Full deviation comes out at this level. The limiter leaves audio below its knee alone
# and bends what is above towards its ceiling.
PROGRAMME_LEVEL = 0.9
KNEE = 0.75
CEILING = 0.95

# Rates that leave the decimation stages at four different rates.
RATES = [300_000, 960_000, 1_024_000, 2_400_000]


def station(sample_rate, deviation_hz, seconds=2.0):
    """A station sending one tone left and right: nine tenths audio, one tenth pilot."""
    times = np.arange(int(sample_rate * seconds)) / sample_rate
    multiplex = (1 - PILOT_SHARE) * np.sin(2 * np.pi * TONE_HZ * times)
    multiplex += PILOT_SHARE * np.sin(2 * np.pi * PILOT_HZ * times)
    phase = 2 * np.pi * deviation_hz * np.cumsum(multiplex) / sample_rate
    return np.exp(1j * phase).astype(np.complex64)


def listen(sample_rate, samples):
    """Run the demodulator thread on the samples and return the left and right audio."""
    session_id = f"test-fm-stereo-level-{sample_rate}-{time.monotonic_ns()}"
    manager = VFOManager()
    manager.update_vfo_state(
        session_id,
        1,
        center_freq=CENTER,
        bandwidth=200_000,
        modulation="fm_stereo",
        active=True,
        squelch=-150,
    )
    iq_queue: queue.Queue = queue.Queue()
    audio_queue: queue.Queue = queue.Queue()
    demodulator = FMStereoDemodulator(iq_queue, audio_queue, session_id, vfo_number=1)
    chunk = int(sample_rate * CHUNK_SECONDS)
    chunks = len(samples) // chunk
    try:
        demodulator.start()
        for index in range(chunks):
            iq_queue.put(
                {
                    "samples": samples[index * chunk : (index + 1) * chunk],
                    "center_freq": CENTER,
                    "sample_rate": sample_rate,
                }
            )
        deadline = time.monotonic() + 60
        while demodulator.stats["iq_chunks_in"] < chunks and time.monotonic() < deadline:
            time.sleep(0.01)
        # Let the last chunk finish.
        time.sleep(0.5)
    finally:
        demodulator.stop()
        demodulator.join(timeout=5)
        manager._session_vfo_states.pop(session_id, None)

    audio = []
    while not audio_queue.empty():
        audio.append(audio_queue.get_nowait()["audio"])
    stereo = np.concatenate(audio).astype(np.float64)
    # The filters have settled after half a second.
    return stereo[0::2][AUDIO_RATE // 2 :], stereo[1::2][AUDIO_RATE // 2 :]


def tone_in(audio):
    """The amplitude of the tone in the audio, and the size of everything else beside it."""
    times = np.arange(len(audio)) / AUDIO_RATE
    wave = np.exp(2j * np.pi * TONE_HZ * times)
    found = 2 * np.mean(audio * np.conj(wave))
    rest = audio - np.real(found * wave)
    return abs(found), np.sqrt(np.mean(rest**2))


def sent_level(deviation_hz):
    """What the station's tone comes out at when nothing holds it back."""
    return PROGRAMME_LEVEL * (1 - PILOT_SHARE) * deviation_hz / FULL_DEVIATION_HZ


def limited(level):
    """What the limiter makes of a level above its knee."""
    return KNEE + (CEILING - KNEE) * np.tanh((level - KNEE) / (CEILING - KNEE))


@pytest.mark.parametrize("sample_rate", RATES)
def test_a_station_is_as_loud_at_every_rate(sample_rate):
    # Half the full deviation, which stays clear of the limiter.
    left, right = listen(sample_rate, station(sample_rate, FULL_DEVIATION_HZ / 2))

    for channel in (left, right):
        level, _ = tone_in(channel)
        assert level == pytest.approx(sent_level(FULL_DEVIATION_HZ / 2), rel=0.02)


@pytest.mark.parametrize("sample_rate", RATES)
def test_a_fully_modulated_station_comes_out_as_it_was_sent(sample_rate):
    left, right = listen(sample_rate, station(sample_rate, FULL_DEVIATION_HZ))

    for channel in (left, right):
        level, rest = tone_in(channel)
        assert level == pytest.approx(sent_level(FULL_DEVIATION_HZ), rel=0.02)
        assert rest < 0.01 * level


def test_a_station_that_deviates_too_far_is_held_under_the_ceiling():
    # A quarter over the full deviation.
    left, right = listen(1_024_000, station(1_024_000, 1.25 * FULL_DEVIATION_HZ))

    unlimited = sent_level(1.25 * FULL_DEVIATION_HZ)
    assert unlimited > CEILING
    for channel in (left, right):
        assert np.max(channel) == pytest.approx(limited(unlimited), abs=0.01)
        assert np.min(channel) == pytest.approx(-limited(unlimited), abs=0.01)


def test_the_limiter_leaves_audio_below_the_knee_as_it_is():
    audio = np.array([-0.75, -0.4, 0.0, 0.2, 0.75])

    np.testing.assert_array_equal(FMStereoDemodulator._limit(audio), audio)


def test_the_limiter_bends_what_is_above_the_knee_towards_the_ceiling():
    bent = FMStereoDemodulator._limit(np.array([0.85, -0.85, 10.0, -10.0]))

    # 0.75 + 0.2 * tanh(0.1 / 0.2)
    assert bent[0] == pytest.approx(0.842423, abs=1e-6)
    assert bent[1] == pytest.approx(-0.842423, abs=1e-6)
    assert bent[2] == pytest.approx(0.95, abs=1e-9)
    assert bent[3] == pytest.approx(-0.95, abs=1e-9)


def test_the_limiter_has_no_step_at_the_knee():
    just_under, just_over = FMStereoDemodulator._limit(np.array([0.75 - 1e-9, 0.75 + 1e-9]))

    assert just_over - just_under == pytest.approx(2e-9, rel=0.01)
