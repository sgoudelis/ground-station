# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""The AM demodulator's DC blocker cuts at 50 Hz and keeps low voice frequencies."""

import queue
import time

import numpy as np
import pytest
from scipy import signal

from demodulators.amdemodulator import AMDemodulator
from vfos.state import VFOManager

pytestmark = pytest.mark.unit

AUDIO_RATE = 44100
SDR_RATE = 2_400_000
# About 109 ms at 2.4 MS/s. A chunk of exactly 100 ms would put the tones on
# multiples of the chunk rate, where per-chunk processing adds energy of its own.
CHUNK = 262_144


def dc_blocker_gain_db(sdr_rate, bandwidth, frequencies):
    """Gain of the DC blocker the demodulator builds for this SDR rate and bandwidth."""
    demodulator = AMDemodulator(queue.Queue(), queue.Queue(), "test-am-dc", vfo_number=1)
    _, decimation = demodulator._design_decimation_filter(sdr_rate, bandwidth)
    intermediate_rate = sdr_rate / decimation
    b, a = demodulator._design_dc_blocker(intermediate_rate)
    _, response = signal.freqz(b, a, worN=frequencies, fs=intermediate_rate)
    return 20 * np.log10(np.abs(response) + 1e-12)


@pytest.mark.parametrize(
    "sdr_rate, bandwidth",
    [
        (2_400_000, 10_000),  # 48 kHz after decimation
        (2_048_000, 10_000),  # 48.8 kHz
        (10_000_000, 10_000),  # 48.1 kHz
        (2_400_000, 30_000),  # 75 kHz
    ],
)
def test_dc_blocker_corner_is_50_hz(sdr_rate, bandwidth):
    dc, corner, voice = dc_blocker_gain_db(sdr_rate, bandwidth, [0.0, 50.0, 1000.0])

    assert dc < -100
    assert corner == pytest.approx(-3.01, abs=0.05)
    assert voice > -0.1


def am_two_tones(count, depth=0.3):
    """An AM carrier at the SDR centre, modulated by 100 Hz and 1 kHz at equal depth."""
    times = np.arange(count) / SDR_RATE
    envelope = 1.0 + depth * np.sin(2 * np.pi * 100.0 * times)
    envelope += depth * np.sin(2 * np.pi * 1000.0 * times)
    return (0.5 * envelope).astype(np.complex64)


def demodulate(samples, chunks):
    """Run the AM demodulator thread on the samples and return its audio."""
    session_id = "test-am-dc-blocker"
    manager = VFOManager()
    manager.update_vfo_state(
        session_id,
        1,
        center_freq=100_000_000,
        bandwidth=10_000,
        modulation="am",
        active=True,
        squelch=-150,
    )
    iq_queue: queue.Queue = queue.Queue()
    audio_queue: queue.Queue = queue.Queue()
    demodulator = AMDemodulator(iq_queue, audio_queue, session_id, vfo_number=1)
    try:
        demodulator.start()
        for index in range(chunks):
            iq_queue.put(
                {
                    "samples": samples[index * CHUNK : (index + 1) * CHUNK],
                    "center_freq": 100_000_000,
                    "sample_rate": SDR_RATE,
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
    return np.concatenate(audio)


def tone_level(audio, frequency):
    """Peak spectrum magnitude within 5 Hz of the frequency."""
    spectrum = np.abs(np.fft.rfft(audio * np.hanning(len(audio))))
    bins = np.fft.rfftfreq(len(audio), 1.0 / AUDIO_RATE)
    return np.max(spectrum[np.abs(bins - frequency) <= 5.0])


def test_am_audio_keeps_a_100_hz_tone():
    chunks = 8
    audio = demodulate(am_two_tones(CHUNK * chunks), chunks)
    # Skip the first 100 ms, where the blocker settles on the carrier level.
    steady = audio[AUDIO_RATE // 10 :]

    assert len(steady) > AUDIO_RATE // 2
    low_db = 20 * np.log10(tone_level(steady, 100.0) / tone_level(steady, 1000.0))
    # A 50 Hz first-order high-pass takes 1 dB off 100 Hz.
    assert low_db > -2.0
