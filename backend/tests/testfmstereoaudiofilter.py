"""The audio filters of the FM stereo demodulator keep the pilot out of the audio.

A station sends a 19 kHz pilot beside its audio. The low-pass filters that take the audio
out of the multiplex are as long in time at every rate after the decimation stages, so
they are as steep in Hz, and no more of the pilot is left in the audio at a high rate
than at a low one.
"""

import queue
import time

import numpy as np
import pytest
from scipy import signal

from demodulators.fmstereodemodulator import FMStereoDemodulator
from vfos.state import VFOManager

pytestmark = pytest.mark.unit

AUDIO_RATE = 44100
CENTRE = 100_000_000
FULL_DEVIATION_HZ = 75e3
TONE_HZ = 1000.0
TONE_SHARE = 0.3
PILOT_SHARE = 0.1
# The audio is resampled a chunk at a time. A chunk this long comes out as a whole number
# of audio samples at each rate below, so the joins between chunks stay out of it.
CHUNK_SECONDS = 0.03
AUDIO_PER_CHUNK = 1323

# The rate after the decimation stages, and the taps the audio filters have there.
TAPS = [
    (192_000, 101),
    (200_000, 101),
    (204_800, 103),
    (240_000, 121),
    (256_000, 129),
    (800_000 / 3, 135),
    (300_000, 151),
    (400_000, 201),
]
RATE_NAMES = [f"{rate / 1e3:.1f}k" for rate, _ in TAPS]


def station(sample_rate, seconds, left_only=False):
    """A station with a tone and the pilot. Its phase is the exact integral of its multiplex."""
    times = np.arange(int(round(sample_rate * seconds)), dtype=np.float64) / sample_rate
    tone = 2 * np.pi * TONE_HZ
    pilot = 2 * np.pi * 19e3
    low = 2 * np.pi * 38e3 - tone
    high = 2 * np.pi * 38e3 + tone
    # Left and right carry the tone, or only left does and half of it rides the subcarrier.
    mono = TONE_SHARE / 2 if left_only else TONE_SHARE
    integral = (1 - PILOT_SHARE) * mono * (1 - np.cos(tone * times)) / tone
    integral += PILOT_SHARE * (1 - np.cos(pilot * times)) / pilot
    if left_only:
        sidebands = np.sin(low * times) / low - np.sin(high * times) / high
        integral += (1 - PILOT_SHARE) * (TONE_SHARE / 2) * 0.5 * sidebands
    return np.exp(2j * np.pi * FULL_DEVIATION_HZ * integral).astype(np.complex64)


class Receiver:
    """The demodulator thread with its queues, fed in whole chunks."""

    def __init__(self, sample_rate, bandwidth):
        self.sample_rate = sample_rate
        self.session_id = f"test-fm-stereo-audio-filter-{sample_rate}-{time.monotonic_ns()}"
        self.manager = VFOManager()
        self.iq_queue: queue.Queue = queue.Queue()
        self.audio_queue: queue.Queue = queue.Queue()
        self.fed = 0
        self.tune(bandwidth)
        self.demodulator = FMStereoDemodulator(
            self.iq_queue, self.audio_queue, self.session_id, vfo_number=1
        )
        self.demodulator.start()

    def tune(self, bandwidth):
        self.manager.update_vfo_state(
            self.session_id,
            1,
            center_freq=CENTRE,
            bandwidth=bandwidth,
            modulation="fm_stereo",
            active=True,
            squelch=-150,
        )

    def feed(self, samples):
        """Queue the samples and wait until the thread has taken them all."""
        chunk = int(round(self.sample_rate * CHUNK_SECONDS))
        for index in range(len(samples) // chunk):
            self.iq_queue.put(
                {
                    "samples": samples[index * chunk : (index + 1) * chunk],
                    "center_freq": CENTRE,
                    "sample_rate": self.sample_rate,
                }
            )
            self.fed += 1
        deadline = time.monotonic() + 60
        while self.demodulator.stats["iq_chunks_in"] < self.fed and time.monotonic() < deadline:
            time.sleep(0.01)
        # Let the last chunk finish.
        time.sleep(0.5)

    def close(self):
        self.demodulator.stop()
        self.demodulator.join(timeout=5)
        self.manager._session_vfo_states.pop(self.session_id, None)

    def audio(self):
        """Left and right audio that has come out so far."""
        parts = []
        while not self.audio_queue.empty():
            parts.append(self.audio_queue.get_nowait()["audio"])
        stereo = np.concatenate(parts).astype(np.float64)
        return stereo[0::2], stereo[1::2]


def listen(sample_rate, bandwidth, left_only=False):
    """Left audio of the station once the filters have settled."""
    receiver = Receiver(sample_rate, bandwidth)
    try:
        receiver.feed(station(sample_rate, 1.5, left_only))
    finally:
        receiver.close()
    return receiver.audio()[0][AUDIO_RATE // 2 :]


def against_the_tone(audio, low, high):
    """The power between two frequencies in dB against the power of the tone."""
    freqs, spectrum = signal.welch(
        audio, AUDIO_RATE, window="blackmanharris", nperseg=8192, noverlap=4096, detrend=False
    )

    def power(first, last):
        return np.sum(spectrum[(freqs >= first) & (freqs < last)])

    return 10 * np.log10(power(low, high) / power(TONE_HZ - 100, TONE_HZ + 100))


def response(taps, rate, frequencies):
    """The filter's gain in dB at the frequencies."""
    _, gain = signal.freqz(taps, 1, worN=2 * np.pi * np.asarray(frequencies, dtype=float) / rate)
    return 20 * np.log10(np.abs(gain))


def audio_filter(rate):
    return FMStereoDemodulator.__new__(FMStereoDemodulator)._design_audio_filters(rate)


# 200 kHz channels leave the stages at 400, 256 and 266.7 kS/s here.
@pytest.mark.parametrize("sample_rate", [400_000, 1_024_000, 2_400_000])
def test_a_wide_channel_leaves_no_more_of_the_pilot_in_the_audio(sample_rate):
    left = listen(sample_rate, 200_000)

    assert against_the_tone(left, 18_900, 19_100) < -76
    assert against_the_tone(left, 16_000, 22_000) < -76


def test_the_pilot_stays_out_of_the_stereo_difference_too():
    left = listen(400_000, 200_000, left_only=True)

    assert against_the_tone(left, 18_900, 19_100) < -68


@pytest.mark.parametrize("rate, taps", TAPS, ids=RATE_NAMES)
def test_the_audio_filter_is_as_long_in_time_at_every_rate(rate, taps):
    assert len(audio_filter(rate)) == taps


@pytest.mark.parametrize("rate", [rate for rate, _ in TAPS[1:]], ids=RATE_NAMES[1:])
def test_the_audio_filter_is_as_steep_at_every_rate(rate):
    taps = audio_filter(rate)

    np.testing.assert_allclose(taps, taps[::-1])
    assert np.max(np.abs(response(taps, rate, np.arange(0, 10_001, 50)))) < 0.03
    assert response(taps, rate, [15_000])[0] == pytest.approx(-6.0, abs=0.1)
    assert np.max(response(taps, rate, np.arange(19_000, 22_051, 10))) < -55


@pytest.mark.parametrize("rate", [192_000, 200_000])
def test_the_audio_filter_is_unchanged_up_to_200_kS(rate):
    before = signal.firwin(101, 15e3 / (rate / 2), window="hamming")

    np.testing.assert_array_equal(audio_filter(rate), before)


def test_a_width_change_takes_the_longer_and_the_shorter_filter_in_its_stride():
    sample_rate = 1_024_000
    samples = station(sample_rate, 0.9)
    receiver = Receiver(sample_rate, 150_000)
    lengths = []
    try:
        for bandwidth in (150_000, 200_000, 150_000):
            receiver.tune(bandwidth)
            receiver.feed(samples)
            demodulator = receiver.demodulator
            lengths.append(
                (
                    len(demodulator.audio_filter_left),
                    len(demodulator.audio_filter_right),
                    len(demodulator.audio_filter_left_state),
                    len(demodulator.audio_filter_right_state),
                )
            )
    finally:
        receiver.close()
    left, right = receiver.audio()

    # 204.8 kS/s, then 256 kS/s, then 204.8 kS/s again.
    assert lengths == [(103, 103, 102, 102), (129, 129, 128, 128), (103, 103, 102, 102)]
    # Every chunk gave its audio, less what waits for a full block of 1024.
    assert len(left) > 90 * AUDIO_PER_CHUNK - 1024
    assert np.all(np.isfinite(left)) and np.all(np.isfinite(right))
    # After the last change the pilot is as far down as before.
    assert against_the_tone(left[-AUDIO_RATE // 2 :], 18_900, 19_100) < -76
