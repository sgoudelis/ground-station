"""Audio recordings keep the channel layout of the demodulator output."""

import json
import queue
import time
import wave

import numpy as np
import pytest

from demodulators.audiorecorder import AudioRecorder

RATE = 44100


def _record(tmp_path, demodulator_type, audio, audio_type=None, written=None):
    """Record one chunk. FM stereo marks its chunks as stereo, the other modes do not mark theirs."""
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
    message = {"audio": audio, "timestamp": time.time()}
    if audio_type:
        message["audio_type"] = audio_type
    audio_queue.put(message)
    deadline = time.time() + 5
    while recorder.total_samples < (written or len(audio)) and time.time() < deadline:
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

    preliminary, (channels, rate, frames), final = _record(
        tmp_path, demodulator_type, audio, audio_type="stereo"
    )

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


def test_stereo_audio_is_mixed_down_for_a_recording_that_began_in_mono(tmp_path):
    # The mode of the VFO changed to FM stereo while it recorded. One second of left and right.
    audio = np.empty(2 * RATE, dtype=np.float32)
    audio[0::2] = 0.5
    audio[1::2] = -0.25

    _, (channels, _, frames), final = _record(
        tmp_path, "FM", audio, audio_type="stereo", written=RATE
    )

    samples = np.frombuffer(frames, dtype="<i2")
    assert channels == 1
    assert len(samples) == RATE
    # Half of left plus right: 0.125 of full scale.
    assert set(samples) == {4095}
    assert final["channels"] == 1
    assert final["duration_seconds"] == pytest.approx(1.0)


@pytest.mark.parametrize("audio_type", [None, "mono"])
def test_mono_audio_goes_to_both_channels_of_a_recording_that_began_in_stereo(tmp_path, audio_type):
    # The mode of the VFO changed from FM stereo to another one while it recorded.
    audio = np.linspace(-0.5, 0.5, RATE, dtype=np.float32)

    _, (channels, _, frames), final = _record(
        tmp_path, "FM_STEREO", audio, audio_type=audio_type, written=2 * RATE
    )

    samples = np.frombuffer(frames, dtype="<i2")
    assert channels == 2
    assert len(samples) == 2 * RATE
    expected = (audio * 32767).astype(np.int16)
    assert np.array_equal(samples[0::2], expected) and np.array_equal(samples[1::2], expected)
    assert final["duration_seconds"] == pytest.approx(1.0)


def test_the_samples_of_each_chunk_are_counted_as_they_arrive_and_as_they_are_written(tmp_path):
    audio_queue = queue.Queue()
    recorder = AudioRecorder(audio_queue, None, "session", str(tmp_path / "recording"), 1)
    recorder.start()
    audio_queue.put({"audio": np.zeros(2000, dtype=np.float32), "audio_type": "stereo"})
    deadline = time.time() + 5
    while recorder.total_samples < 1000 and time.time() < deadline:
        time.sleep(0.01)
    recorder.stop()

    assert recorder.stats["audio_samples_in"] == 2000
    assert recorder.stats["samples_written"] == 1000
    assert recorder.stats["bytes_written"] == 2000
