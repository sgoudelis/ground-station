"""A playback is told by its recording which file, frequency and sample rate it has."""

import asyncio
import copy
import json
import logging
import queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from handlers.entities import sdr as sdrhandlers
from pipeline.orchestration import processlifecycle
from pipeline.orchestration.processlifecycle import ProcessLifecycleManager
from session import service, store, tracker
from session.background import background_sessions
from session.tracker import session_tracker
from workers import sigmfplaybackworker as worker

SDR = "sigmf-playback"
RATE = 15000
BLOCK = 1024  # 15 kS/s with a 1024-point FFT gives 1024-sample blocks
HIGH, LOW = 437.5e6, 145.8e6
# Recording B holds other samples than A, so a played block says which file it came from.
B_FIRST_SAMPLE = 1_000_000
ANOTHER_RECORDING = "Stop the playback before choosing another recording."
OWN_SETTINGS = "A recording is played on its own frequency and at its own sample rate."


class Database:
    async def __aenter__(self):
        return Mock()

    async def __aexit__(self, *_args):
        return False


class Socket:
    def __init__(self):
        self.emitted = []

    async def enter_room(self, _sid, _room):
        return None

    async def leave_room(self, _sid, _room):
        return None

    async def emit(self, event, payload=None, **_kwargs):
        self.emitted.append((event, payload))


class FakeClock:
    """Stands in for the time module in the worker: sleeping advances the clock."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Station:
    """The real handler, session service, process manager and playback worker.

    The worker is not started as a process. `play` runs it in the test, on the queues the
    process manager made for it, for as many blocks as asked.
    """

    def __init__(self, monkeypatch, folder):
        self.folder = folder
        self.loop = asyncio.new_event_loop()
        self.socket = Socket()
        self.started = []
        processes: dict = {}
        manager = sdrhandlers.process_manager
        lifecycle = manager.lifecycle_manager
        for owner in (manager, lifecycle, lifecycle.demodulator_manager):
            monkeypatch.setattr(owner, "processes", processes)
        monkeypatch.setattr(lifecycle, "sio", self.socket)
        monkeypatch.setattr(lifecycle, "_create_ready_waiter", Mock(return_value=None))
        monkeypatch.setattr(lifecycle, "_wait_until_sdr_ready", AsyncMock())
        monkeypatch.setattr(lifecycle, "_monitor_data_queue", AsyncMock())
        monkeypatch.setattr(
            processlifecycle,
            "probe_sdr_parameters",
            AsyncMock(return_value={"success": False, "error": "not probed"}),
        )
        monkeypatch.setattr(processlifecycle.multiprocessing, "Queue", queue.Queue)
        monkeypatch.setattr(processlifecycle, "SharedIQQueue", lambda maxsize: queue.Queue())
        monkeypatch.setattr(processlifecycle, "IQBroadcaster", Mock())

        def start_process(**arguments):
            self.started.append(arguments["args"])
            return Mock(pid=42, is_alive=lambda: True)

        monkeypatch.setattr(processlifecycle.multiprocessing, "Process", start_process)
        monkeypatch.setattr(service.runtimestate, "process_manager", manager)
        monkeypatch.setattr(service.runtimestate, "audio_consumer", None)
        monkeypatch.setattr(sdrhandlers, "AsyncSessionLocal", Database)
        monkeypatch.setattr(background_sessions, "sessions", {})
        monkeypatch.setattr(background_sessions, "controllers", {})
        for name in ("_session_sdr_map", "_session_vfo_map", "_session_metadata"):
            monkeypatch.setattr(session_tracker, name, {})
        self.sessions: dict = {}
        for module in (service, store, tracker, processlifecycle, sdrhandlers):
            monkeypatch.setattr(module, "active_sdr_clients", self.sessions)
        monkeypatch.setattr(worker, "time", FakeClock())
        monkeypatch.setattr(
            worker.psutil,
            "Process",
            lambda: SimpleNamespace(
                cpu_percent=lambda: 0.0,
                memory_info=lambda: SimpleNamespace(rss=0),
                memory_percent=lambda: 0.0,
            ),
        )
        self.monkeypatch = monkeypatch
        self.processes = processes
        self.lifecycle = lifecycle

    def recording(self, name, captures, rate=RATE, first_sample=0, count=6 * BLOCK):
        """Write a recording whose samples carry their own position, and return its path."""
        base = self.folder / name
        positions = (np.arange(count) + first_sample).astype(np.float32).astype(np.complex64)
        positions.tofile(f"{base}.sigmf-data")
        description = {"core:datatype": "cf32_le"}
        if rate is not None:
            description["core:sample_rate"] = rate
        (self.folder / f"{name}.sigmf-meta").write_text(
            json.dumps({"global": description, "captures": captures})
        )
        return str(base)

    def call(self, command, page, **data):
        return self.loop.run_until_complete(
            sdrhandlers.sdr_command_routing(
                self.socket, command, {"selectedSDRId": SDR, **data}, logging.getLogger(), page
            )
        )

    def configure(self, page, recording, frequency, rate=RATE, **settings):
        """What the waterfall page sends when a recording is chosen or a setting changes."""
        return self.call(
            "configure-sdr",
            page,
            recordingPath=recording,
            centerFrequency=frequency,
            sampleRate=rate,
            fftSize=BLOCK,
            **settings,
        )

    def press_play(self, page, **settings):
        reply = self.call("start-streaming", page, **settings)
        # The process manager starts a task that watches the worker. Let it finish.
        self.loop.run_until_complete(asyncio.sleep(0))
        return reply

    @property
    def running(self):
        return self.processes[SDR]

    def play(self, blocks):
        """Run the worker for that many blocks and return those that reached the demodulators."""
        handled = []
        stop_event = self.started[0][2]

        def handle(block_samples):
            handled.append(1)
            if len(handled) == blocks:
                stop_event.set()
            return block_samples

        self.monkeypatch.setattr(worker, "remove_dc_offset", handle)
        worker.sigmf_playback_worker_process(*self.started[0])
        return list(self.started[0][4].queue)

    def close(self):
        self.loop.close()


@pytest.fixture
def station(monkeypatch, tmp_path):
    monkeypatch.setenv("GS_SIGMF_ALLOWED_DIRS", str(tmp_path))
    bench = Station(monkeypatch, tmp_path)
    yield bench
    bench.close()


def _capture(start, frequency):
    return {"core:sample_start": start, "core:frequency": frequency}


def _first_positions(chunks):
    return [int(chunk["samples"][0].real) for chunk in chunks]


def _playing(station, page="page-a", frequency=HIGH):
    """Start a playback of recording A from that page and return the recording's path."""
    recording = station.recording("pass-a", [_capture(0, HIGH)])
    assert station.configure(page, recording, frequency)["success"]
    assert station.press_play(page)["success"]
    return recording


def test_a_playback_starts_with_the_frequency_and_rate_of_its_recording(station):
    recording = station.recording("pass-a", [_capture(0, HIGH)])

    # The dial and the rate of the page are not those of the recording.
    reply = station.configure("page-a", recording, 436.0e6, rate=24000)
    started = station.press_play("page-a")

    assert reply["success"] and started["success"]
    told = reply["data"]["config"]
    assert (told["center_freq"], told["sample_rate"]) == (HIGH, RATE)
    live = station.running["config"]
    assert (live["center_freq"], live["sample_rate"]) == (HIGH, RATE)
    chunks = station.play(3)
    assert [(chunk["center_freq"], chunk["sample_rate"]) for chunk in chunks] == [(HIGH, RATE)] * 3


@pytest.mark.parametrize(
    ("captures", "rate", "frequency"),
    [
        # Captures out of order: the playback starts in the one with the first sample.
        ([_capture(3000, LOW), _capture(0, HIGH)], RATE, HIGH),
        # Two captures for the first sample: the later one counts.
        ([_capture(0, LOW), _capture(0, HIGH)], RATE, HIGH),
        # No capture starts at the first sample: the first one counts from the start.
        ([_capture(500, LOW)], RATE, LOW),
        ([{"core:sample_start": None, "core:frequency": LOW}, _capture(3000, HIGH)], RATE, LOW),
        # Nothing said: the defaults of the playback.
        ([{"core:sample_start": 0}], RATE, 100e6),
        ([], RATE, 100e6),
        ([_capture(0, HIGH)], None, HIGH),
        # A frequency written as a whole number.
        ([_capture(0, int(HIGH))], RATE, HIGH),
    ],
)
def test_the_page_is_told_what_the_playback_of_a_recording_uses(station, captures, rate, frequency):
    recording = station.recording("pass-a", captures, rate=rate)

    reply = station.configure("page-a", recording, 436.0e6, rate=24000)
    station.press_play("page-a")
    first = station.play(1)[0]

    told = reply["data"]["config"]
    assert (told["center_freq"], told["sample_rate"]) == (frequency, rate or 2.048e6)
    assert (first["center_freq"], first["sample_rate"]) == (frequency, rate or 2.048e6)
    assert isinstance(told["center_freq"], float) and isinstance(told["sample_rate"], float)


def test_a_recording_that_cannot_be_read_is_not_configured(station):
    reply = station.configure("page-a", str(station.folder / "missing"), HIGH)

    assert not reply["success"]
    assert "missing.sigmf-meta" in reply["error"]
    assert station.sessions == {}


@pytest.mark.parametrize(("frequency", "rate"), [(145.9e6, RATE), (HIGH, 24000), (145.9e6, 24000)])
def test_a_running_playback_refuses_another_frequency_or_rate(station, frequency, rate):
    recording = _playing(station)
    station.running["iq_queue_fft"].put("a block waiting for the waterfall")
    station.socket.emitted.clear()

    reply = station.configure("page-a", recording, frequency, rate=rate)

    assert not reply["success"]
    assert reply["error"] == OWN_SETTINGS
    told = reply["data"]["config"]
    assert (told["center_freq"], told["sample_rate"]) == (HIGH, RATE)
    # Nothing was changed, sent to the worker, thrown away or announced.
    live = station.running["config"]
    assert (live["center_freq"], live["sample_rate"], live["config_revision"]) == (HIGH, RATE, 0)
    assert station.running["config_queue"].qsize() == 1
    assert list(station.running["iq_queue_fft"].queue) == ["a block waiting for the waterfall"]
    assert "pending_decoder_restart" not in station.running
    assert [event for event, _payload in station.socket.emitted] == ["sdr-config-error"]
    chunks = station.play(2)
    assert [(chunk["center_freq"], chunk["sample_rate"]) for chunk in chunks] == [(HIGH, RATE)] * 2


@pytest.mark.parametrize(
    ("request_for", "message"),
    [
        ({"center_freq": LOW}, OWN_SETTINGS),
        ({"sample_rate": 24000}, OWN_SETTINGS),
        ({"recording_path": "another"}, ANOTHER_RECORDING),
    ],
)
def test_a_running_playback_refuses_the_same_from_any_other_caller(station, request_for, message):
    _playing(station)
    station.running["iq_queue_fft"].put("a block waiting for the waterfall")
    station.socket.emitted.clear()

    update = station.lifecycle.update_configuration(SDR, request_for)
    with pytest.raises(ValueError, match=message):
        station.loop.run_until_complete(update)

    live = station.running["config"]
    assert (live["center_freq"], live["sample_rate"], live["config_revision"]) == (HIGH, RATE, 0)
    assert station.running["config_queue"].qsize() == 1
    assert list(station.running["iq_queue_fft"].queue) == ["a block waiting for the waterfall"]
    assert "pending_decoder_restart" not in station.running
    assert station.socket.emitted == []


def test_a_running_playback_refuses_another_recording(station):
    playing = _playing(station)
    other = station.recording("pass-b", [_capture(0, LOW)], rate=24000, first_sample=B_FIRST_SAMPLE)
    station.socket.emitted.clear()

    # A second page chooses another recording and confirms the takeover.
    reply = station.configure("page-b", other, LOW, rate=24000, forceTakeover=True)

    assert not reply["success"]
    assert reply["error"] == ANOTHER_RECORDING
    assert reply["data"]["config"]["recording_path"] == f"{playing}.sigmf-meta"
    live = station.running["config"]
    assert (live["recording_path"], live["center_freq"]) == (f"{playing}.sigmf-meta", HIGH)
    assert station.running["config_queue"].qsize() == 1
    assert "sdr-config" not in [event for event, _payload in station.socket.emitted]
    chunks = station.play(3)
    assert _first_positions(chunks) == [0, BLOCK, 2 * BLOCK]
    assert {chunk["center_freq"] for chunk in chunks} == {HIGH}


@pytest.mark.parametrize(("frequency", "rate"), [(145.9e6, RATE), (HIGH, 24000)])
def test_a_refused_request_is_not_kept_for_the_next_start(station, frequency, rate):
    recording = _playing(station)
    kept = copy.deepcopy(station.sessions)

    assert not station.configure("page-a", recording, frequency, rate=rate, fftAveraging=4)[
        "success"
    ]

    assert station.sessions == kept
    # A start that sends no settings first, as a second Play from the same page would be.
    station.processes.clear()
    assert station.press_play("page-a")["success"]
    live = station.running["config"]
    assert (live["center_freq"], live["sample_rate"], live["fft_averaging"]) == (HIGH, RATE, 1)


def test_a_refused_recording_is_not_kept_for_the_next_start(station):
    _playing(station)
    other = station.recording("pass-b", [_capture(0, LOW)], rate=24000, first_sample=B_FIRST_SAMPLE)
    kept = copy.deepcopy(station.sessions)

    assert not station.configure("page-b", other, LOW, rate=24000, forceTakeover=True)["success"]

    assert station.sessions == kept
    station.processes.clear()
    reply = station.press_play("page-b")
    assert not reply["success"]
    assert station.processes == {}


@pytest.mark.parametrize("frequency", [HIGH, int(HIGH)])
def test_a_running_playback_takes_its_other_settings(station, frequency):
    recording = _playing(station)
    station.socket.emitted.clear()

    reply = station.configure("page-a", recording, frequency, fftAveraging=4)

    assert reply["success"]
    assert station.running["config"]["fft_averaging"] == 4
    assert station.running["config"]["config_revision"] == 1
    updates = list(station.running["config_queue"].queue)
    assert len(updates) == 2 and updates[1]["fft_averaging"] == 4
    assert [event for event, _payload in station.socket.emitted] == ["sdr-config"]


def test_a_running_playback_is_still_moved_to_another_position(station):
    _playing(station)

    reply = station.call("seek-playback", "page-a", positionSeconds=4 * BLOCK / RATE)

    assert reply["success"]
    assert _first_positions(station.play(2)) == [4 * BLOCK, 5 * BLOCK]


def test_a_page_cannot_start_another_recording_over_a_running_one(station):
    other = station.recording("pass-b", [_capture(0, LOW)], rate=24000, first_sample=B_FIRST_SAMPLE)
    # The second page chose its recording while nothing was playing.
    assert station.configure("page-b", other, LOW, rate=24000)["success"]
    playing = _playing(station)
    clients = set(station.running["clients"])
    station.socket.emitted.clear()

    reply = station.press_play("page-b", forceTakeover=True)

    assert not reply["success"]
    assert reply["error"] == f"Failed to start SDR stream: {ANOTHER_RECORDING}"
    assert station.running["clients"] == clients
    live = station.running["config"]
    assert (live["recording_path"], live["center_freq"], live["sample_rate"]) == (
        f"{playing}.sigmf-meta",
        HIGH,
        RATE,
    )
    assert station.running["config_queue"].qsize() == 1
    assert station.socket.emitted == []
    assert _first_positions(station.play(2)) == [0, BLOCK]


def test_a_second_page_takes_over_the_recording_that_is_playing(station):
    recording = station.recording("pass-a", [_capture(0, HIGH)])
    # The second page chose the same recording, with its dial somewhere else.
    assert station.configure("page-b", recording, 436.0e6, rate=24000)["success"]
    assert station.configure("page-a", recording, HIGH)["success"]
    assert station.press_play("page-a")["success"]

    reply = station.press_play("page-b", forceTakeover=True)

    assert reply["success"]
    assert len(station.running["clients"]) == 2
    live = station.running["config"]
    assert (live["center_freq"], live["sample_rate"]) == (HIGH, RATE)
    chunks = station.play(2)
    assert [(chunk["center_freq"], chunk["sample_rate"]) for chunk in chunks] == [(HIGH, RATE)] * 2


@pytest.mark.parametrize(
    "request_for",
    [
        {"recording_path": "other"},
        {"center_freq": 146e6},
        {"sample_rate": 1e6},
        {"recording_path": "other", "center_freq": 146e6, "sample_rate": 1e6},
    ],
)
def test_a_receiver_takes_what_a_playback_refuses(request_for):
    receiver = {
        "device": {"type": "rtlsdrusbv4"},
        "config": {"recording_path": "", "center_freq": 145e6, "sample_rate": 2e6},
    }

    assert ProcessLifecycleManager.check_playback_request(receiver, request_for) is None
    with pytest.raises(ValueError):
        ProcessLifecycleManager.check_playback_request(
            {**receiver, "device": {"type": "sigmfplayback"}}, request_for
        )
