# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""The FM demodulators produce audio at 44.1 kHz and at the right pitch at any SDR rate."""

import queue
import time

import numpy as np
import pytest

from demodulators.fmdemodulator import FMDemodulator
from demodulators.fmstereodemodulator import FMStereoDemodulator
from vfos.state import VFOManager

pytestmark = pytest.mark.unit

CHUNK = 262144
TONE_HZ = 1000.0
AUDIO_RATE = 44100

# 2.4 and 3.2 MS/s need a decimation that is not a multiple of 5 (12 and 16).
# 2.048 MS/s uses a single stage and 10 MS/s a multiple of 5.
RATES = [2_400_000, 3_200_000, 2_048_000, 10_000_000]


def fm_tone(sample_rate, count, deviation=5000.0):
    """An FM carrier at the SDR centre, modulated by a 1 kHz tone."""
    times = np.arange(count) / sample_rate
    phase = (deviation / TONE_HZ) * np.sin(2 * np.pi * TONE_HZ * times)
    return np.exp(1j * phase).astype(np.complex64)


def demodulate(demodulator_class, modulation, bandwidth, sample_rate, chunks=8):
    """Run the demodulator thread on an FM tone and return its audio and the input length."""
    session_id = f"test-fm-decimation-{demodulator_class.__name__}-{sample_rate}"
    manager = VFOManager()
    manager.update_vfo_state(
        session_id,
        1,
        center_freq=100_000_000,
        bandwidth=bandwidth,
        modulation=modulation,
        active=True,
        squelch=-150,
    )
    iq_queue: queue.Queue = queue.Queue()
    audio_queue: queue.Queue = queue.Queue()
    demodulator = demodulator_class(iq_queue, audio_queue, session_id, vfo_number=1)
    samples = fm_tone(sample_rate, CHUNK * chunks)
    try:
        demodulator.start()
        for index in range(chunks):
            iq_queue.put(
                {
                    "samples": samples[index * CHUNK : (index + 1) * CHUNK],
                    "center_freq": 100_000_000,
                    "sample_rate": sample_rate,
                }
            )
        deadline = time.monotonic() + 30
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
    return np.concatenate(audio), len(samples)


def dominant_frequency(audio):
    """The strongest tone in the audio, assuming it plays at 44.1 kHz."""
    spectrum = np.abs(np.fft.rfft(audio * np.hanning(len(audio))))
    spectrum[:10] = 0  # Ignore DC.
    return np.argmax(spectrum) * AUDIO_RATE / len(audio)


@pytest.mark.parametrize("sample_rate", RATES)
def test_fm_audio_rate_and_pitch(sample_rate):
    audio, input_samples = demodulate(FMDemodulator, "fm", 12500, sample_rate)

    seconds = input_samples / sample_rate
    # Output leaves in 1024-sample chunks, so allow for the part still buffered.
    assert abs(len(audio) - AUDIO_RATE * seconds) <= 2048
    assert dominant_frequency(audio[len(audio) // 4 :]) == pytest.approx(TONE_HZ, rel=0.01)


@pytest.mark.parametrize("sample_rate", RATES)
def test_fm_stereo_audio_rate_and_pitch(sample_rate):
    audio, input_samples = demodulate(FMStereoDemodulator, "fm_stereo", 150000, sample_rate)
    left = audio[0::2]

    seconds = input_samples / sample_rate
    assert abs(len(left) - AUDIO_RATE * seconds) <= 2048
    assert dominant_frequency(left[len(left) // 4 :]) == pytest.approx(TONE_HZ, rel=0.01)


@pytest.mark.parametrize("demodulator_class", [FMDemodulator, FMStereoDemodulator])
@pytest.mark.parametrize("sample_rate", [2_400_000, 2_880_000, 3_200_000, 20_000_000])
def test_reported_decimation_is_what_the_stages_do(demodulator_class, sample_rate):
    demodulator = demodulator_class(queue.Queue(), queue.Queue(), "test-fm-stages", vfo_number=1)
    stages, total = demodulator._design_decimation_filter(sample_rate, 12500)

    assert total == int(np.prod([factor for _, factor in stages]))
