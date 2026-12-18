"""Audio recordings keep the channel layout of the demodulator output."""

import json
import queue
import time
import wave

import numpy as np
import pytest

from demodulators.audiorecorder import AudioRecorder

RATE = 44100


def _record(tmp_path, demodulator_type, audio):
    audio_queue = queue.Queue()
    path = tmp_path / "recording"
    recorder = AudioRecorder(
        audio_queue,
        None,
        "session",
        str(path),
        1,
        sample_rate=RATE,
        demodulator_type=demodulator_type,
    )
    preliminary = json.loads(path.with_suffix(".json").read_text())
    recorder.start()
    audio_queue.put({"audio": audio, "timestamp": time.time()})
    deadline = time.time() + 5
    while recorder.total_samples < len(audio) and time.time() < deadline:
        time.sleep(0.01)
    recorder.stop()
    with wave.open(str(path.with_suffix(".wav"))) as wav:
        written = wav.getnchannels(), wav.getframerate(), wav.readframes(wav.getnframes())
    final = json.loads(path.with_suffix(".json").read_text())
    return preliminary, written, final


@pytest.mark.parametrize("demodulator_type", ["FM_STEREO", "fm_stereo"])
def test_a_stereo_recording_is_written_as_two_channels(tmp_path, demodulator_type):
    # One second of interleaved left and right samples.
    audio = np.empty(2 * RATE, dtype=np.float32)
    audio[0::2] = 0.5
    audio[1::2] = -0.25

    preliminary, (channels, rate, frames), final = _record(tmp_path, demodulator_type, audio)

    assert (channels, rate) == (2, RATE)
    samples = np.frombuffer(frames, dtype="<i2")
    assert len(samples) == 2 * RATE
    assert set(samples[0::2]) == {16383} and set(samples[1::2]) == {-8191}
    assert preliminary["channels"] == final["channels"] == 2
    assert final["duration_seconds"] == pytest.approx(1.0)


@pytest.mark.parametrize("demodulator_type", ["FM", "AM", ""])
def test_other_recordings_stay_mono(tmp_path, demodulator_type):
    audio = np.full(RATE, 0.5, dtype=np.float32)

    preliminary, (channels, rate, frames), final = _record(tmp_path, demodulator_type, audio)

    assert (channels, rate) == (1, RATE)
    assert len(np.frombuffer(frames, dtype="<i2")) == RATE
    assert preliminary["channels"] == final["channels"] == 1
    assert final["duration_seconds"] == pytest.approx(1.0)
