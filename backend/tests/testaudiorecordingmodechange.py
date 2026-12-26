"""A running audio recording goes on when the demodulator of its VFO is replaced."""

import queue
import time
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from demodulators.amdemodulator import AMDemodulator
from demodulators.audiorecorder import AudioRecorder
from demodulators.fmdemodulator import FMDemodulator
from demodulators.fmstereodemodulator import FMStereoDemodulator
from pipeline.managers.audiorecordermanager import AudioRecorderManager
from pipeline.managers.demodulatormanager import DemodulatorManager
from pipeline.streaming.iqbroadcaster import IQBroadcaster
from server import runtimestate
from vfos.state import VFOManager

pytestmark = pytest.mark.unit

RATE = 1_000_000
CHUNK = 100_000
CENTRE = 100_000_000
TONE = 1000.0
AUDIO_RATE = 44100
SDR = "sdr"
SESSION = "recording-mode-change"


def _time(index):
    return (index * CHUNK + np.arange(CHUNK)) / RATE


def _fm(deviation):
    def chunk(index):
        phase = (deviation / TONE) * np.sin(2 * np.pi * TONE * _time(index))
        return np.exp(1j * phase).astype(np.complex64)

    return chunk


def _am(index):
    return (0.5 * (1.0 + 0.5 * np.sin(2 * np.pi * TONE * _time(index)))).astype(np.complex64)


# The demodulator of each mode, the width of its VFO and a signal that carries a 1 kHz tone.
MODES = {
    "fm": (FMDemodulator, 12_500, _fm(1500.0)),
    "am": (AMDemodulator, 10_000, _am),
    "fm_stereo": (FMStereoDemodulator, 200_000, _fm(30_000.0)),
}


class _Station:
    """The real broadcasters, managers, demodulators and recorder of one receiver."""

    def __init__(self, folder):
        self.path = str(folder / "recording")
        self.vfos = VFOManager()
        self.source = queue.Queue()
        self.iq = IQBroadcaster(self.source, SDR)
        self.iq.start()
        self.processes = {SDR: {"iq_broadcaster": self.iq}}
        self.demodulators = DemodulatorManager(self.processes)
        self.recorders = AudioRecorderManager(self.processes)
        self.sent = 0

    def entry(self, session=SESSION, vfo=1):
        return self.processes[SDR]["demodulators"][session][vfo]

    def tune(self, mode, session=SESSION, vfo=1):
        """Set the mode the way the VFO handler does: the state first, then the demodulator."""
        demodulator, bandwidth, _ = MODES[mode]
        self.vfos.update_vfo_state(
            session,
            vfo,
            center_freq=CENTRE,
            bandwidth=bandwidth,
            modulation=mode,
            active=True,
            squelch=-150,
        )
        assert self.demodulators.start_demodulator(SDR, session, demodulator, None, vfo_number=vfo)
        self.mode = mode

    def record(self):
        assert self.recorders.start_audio_recorder(
            SDR,
            SESSION,
            1,
            AudioRecorder,
            recording_path=self.path,
            sample_rate=AUDIO_RATE,
            demodulator_type=self.mode,
        )
        return self.recorders.get_active_recorder(SDR, SESSION, 1)

    def receive(self, chunks=4):
        """Feed the signal of the current mode, one chunk at a time as the demodulator takes them."""
        for _ in range(chunks):
            demodulator = self.entry()["instance"]
            before = demodulator.stats["iq_chunks_in"]
            samples = MODES[self.mode][2](self.sent)
            self.source.put({"samples": samples, "center_freq": CENTRE, "sample_rate": RATE})
            self.sent += 1
            _wait(lambda: demodulator.stats["iq_chunks_in"] > before)

    def stop_recording(self):
        """Finish the recording and return its channels, and the samples of its first channel."""
        assert self.recorders.stop_audio_recorder(SDR, SESSION, 1)
        with wave.open(f"{self.path}.wav") as wav:
            channels = wav.getnchannels()
            samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        return channels, samples[0::channels]

    def close(self):
        if self.recorders.is_vfo_recording(SDR, SESSION, 1):
            self.recorders.stop_audio_recorder(SDR, SESSION, 1)
        for session in list(self.processes[SDR].get("demodulators", {})):
            self.demodulators.stop_demodulator(SDR, session)
            self.vfos._session_vfo_states.pop(session, None)
        self.iq.stop()
        self.iq.join(timeout=3)


def _wait(done, seconds=10):
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        time.sleep(0.005)
    return done()


def _tone(samples):
    """The strongest frequency in a stretch of audio, in Hz."""
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
    return float(np.argmax(spectrum[1:]) + 1) * AUDIO_RATE / len(samples)


@pytest.fixture
def station(tmp_path, monkeypatch):
    # The queue the browser audio is read from. Nobody reads it here, so it has no limit.
    monkeypatch.setattr(runtimestate, "audio_queue", queue.Queue())
    station = _Station(tmp_path)
    yield station
    station.close()


@pytest.mark.parametrize(
    ("first", "second", "channels"),
    [("fm", "am", 1), ("fm", "fm_stereo", 1), ("fm_stereo", "fm", 2), ("am", "fm", 1)],
)
def test_a_recording_goes_on_when_the_mode_changes(station, first, second, channels):
    station.tune(first)
    recorder = station.record()
    station.receive()
    assert _wait(lambda: recorder.stats["samples_written"] > 0)

    station.tune(second)
    assert type(station.entry()["instance"]) is MODES[second][0]
    before = recorder.stats["samples_written"]
    station.receive()

    # A fifth of a second of the new mode's audio, in the layout of the file.
    assert _wait(lambda: recorder.stats["samples_written"] >= before + channels * AUDIO_RATE // 5)
    assert recorder.stats["errors"] == 0
    written, samples = station.stop_recording()
    assert written == channels
    # In the wrong layout the tone would be recorded at half or at twice its pitch.
    assert _tone(samples[-AUDIO_RATE // 5 :]) == pytest.approx(TONE, abs=30)


def test_a_recording_goes_on_when_the_demodulator_is_stopped_and_started_again(station):
    station.tune("fm")
    recorder = station.record()
    station.receive()
    assert _wait(lambda: recorder.stats["samples_written"] > 0)

    # A decoder that is switched on and off again stops the demodulator and starts a new one.
    assert station.demodulators.stop_demodulator(SDR, SESSION, 1)
    station.tune("fm")
    before = recorder.stats["samples_written"]
    station.receive()

    assert _wait(lambda: recorder.stats["samples_written"] >= before + AUDIO_RATE // 5)


def test_a_stopped_recording_no_longer_listens_to_the_demodulator_that_took_over(station):
    station.tune("fm")
    station.record()
    station.tune("am")
    listening = set(station.entry()["audio_broadcaster"].subscribers)
    assert listening == {f"web_audio:{SESSION}:vfo1", f"audio_recorder:{SESSION}:vfo1"}

    station.stop_recording()

    assert set(station.entry()["audio_broadcaster"].subscribers) == {f"web_audio:{SESSION}:vfo1"}


@pytest.mark.parametrize(("session", "vfo"), [(SESSION, 2), ("another-session", 1)])
def test_a_recording_listens_only_to_its_own_vfo(station, session, vfo):
    station.tune("fm")
    station.record()

    station.tune("am", session=session, vfo=vfo)

    other = station.entry(session, vfo)["audio_broadcaster"]
    assert set(other.subscribers) == {f"web_audio:{session}:vfo{vfo}"}
