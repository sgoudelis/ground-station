import queue
import threading
from types import SimpleNamespace

import pytest
from socketio import Manager

from demodulators.iqrecorder import IQRecorder
from monitoring.performancemonitor import PerformanceMonitor


class APRSDecoder:
    """Minimal process-decoder shape before its first child stats update."""

    def __init__(self):
        self.iq_queue = queue.Queue(maxsize=10)
        self.stats_lock = threading.Lock()
        self.stats = {}

    def is_alive(self):
        return True


def test_poll_decoders_keeps_starting_process_decoder_visible_without_stats():
    monitor = PerformanceMonitor.__new__(PerformanceMonitor)
    monitor.previous_snapshots = {}
    decoder = APRSDecoder()

    metrics = monitor._poll_decoders(
        "sdr-1",
        {"decoders": {"session-1": {1: {"instance": decoder}}}},
        time_delta=2.0,
    )

    entry = metrics["session-1_vfo1"]
    assert entry["type"] == "APRSDecoder"
    assert entry["is_alive"] is True
    assert entry["input_queue_size"] == 0
    assert entry["connections"] == [{"source_type": "iq_broadcaster", "source_id": "iq_sdr-1"}]


@pytest.mark.parametrize("decoder_type", ["RadiosondeDecoder", "LoRaDecoder", "NewDecoder"])
@pytest.mark.parametrize("has_stats", [False, True])
def test_decoder_input_capability_connects_iq_consumers_and_reports_iq_rates(
    decoder_type, has_stats
):
    monitor = PerformanceMonitor.__new__(PerformanceMonitor)
    monitor.previous_snapshots = {}
    decoder = type(decoder_type, (APRSDecoder,), {})()
    stats = {"iq_chunks_in": 12, "samples_in": 48000, "data_messages_out": 2} if has_stats else {}

    metrics = monitor._poll_decoders(
        "sdr-2",
        {
            "decoders": {
                "session-1": {2: {"instance": decoder, "needs_raw_iq": True, "stats": stats}}
            }
        },
        time_delta=2.0,
    )

    entry = metrics["session-1_vfo2"]
    assert entry["connections"] == [{"source_type": "iq_broadcaster", "source_id": "iq_sdr-2"}]
    assert entry["rates"]["iq_chunks_in_per_sec"] == (6 if has_stats else 0)
    assert entry["rates"]["iq_samples_in_per_sec"] == (24000 if has_stats else 0)
    assert "audio_samples_in_per_sec" not in entry["rates"]


def test_explicit_audio_input_capability_takes_precedence_over_legacy_type_fallback():
    monitor = PerformanceMonitor.__new__(PerformanceMonitor)
    monitor.previous_snapshots = {}

    metrics = monitor._poll_decoders(
        "sdr-1",
        {"decoders": {"session-1": {1: {"instance": APRSDecoder(), "needs_raw_iq": False}}}},
        time_delta=2.0,
    )

    entry = metrics["session-1_vfo1"]
    assert entry["connections"] == [
        {"source_type": "audio_broadcaster", "source_id": "audio_session-1_1"}
    ]
    assert "audio_samples_in_per_sec" in entry["rates"]
    assert "iq_samples_in_per_sec" not in entry["rates"]


def test_recorder_metrics_name_the_recording(tmp_path):
    monitor = PerformanceMonitor.__new__(PerformanceMonitor)
    monitor.previous_snapshots = {}
    recorder = IQRecorder(
        queue.Queue(), None, "session-1", str(tmp_path / "NOAA-19_20261210_101500")
    )
    try:
        metrics = monitor._poll_recorders(
            "sdr-1", {"recorders": {"session-1": {"instance": recorder}}}, time_delta=1.0
        )
    finally:
        recorder.data_file.close()

    assert metrics["session-1"]["recording_name"] == "NOAA-19_20261210_101500"
    # The gap counters reach the dialog with the rest of the recorder's stats.
    assert metrics["session-1"]["stats"]["missing_chunks"] == 0


@pytest.fixture
def audio_monitor(monkeypatch):
    """Use real Socket.IO room membership without starting workers or a server."""
    rooms = Manager()
    sessions = {
        sid: {"REMOTE_ADDR": f"192.168.1.{index}", "HTTP_USER_AGENT": sid}
        for index, sid in enumerate(("browser-1", "browser-2", "unrelated"), start=1)
    }
    monkeypatch.setattr("monitoring.performancemonitor.SESSIONS", sessions)
    for sid in sessions:
        rooms.basic_enter_room(sid, "/", sid, eio_sid=f"eio-{sid}")
    consumer = SimpleNamespace(
        session_stats_lock=threading.Lock(),
        session_stats={},
        audio_queue=queue.Queue(),
        sio=SimpleNamespace(manager=rooms),
        is_alive=lambda: True,
    )
    monitor = PerformanceMonitor.__new__(PerformanceMonitor)
    monitor.previous_snapshots = {}
    monitor.process_manager = SimpleNamespace(processes={}, get_audio_consumer=lambda: consumer)
    return monitor, consumer


@pytest.mark.unit
@pytest.mark.parametrize("source_id", ["receiving-123", "internal:continuous-123", "browser-1"])
def test_audio_streamer_preserves_source_stats_and_routes_to_room_members(audio_monitor, source_id):
    monitor, consumer = audio_monitor
    monitor.process_manager.processes = {"sdr-1": {"demodulators": {source_id: {3: {}}}}}
    consumer.session_stats[source_id] = {
        "audio_chunks_in": 90,
        "audio_samples_in": 92160,
        "messages_emitted": 90,
        "last_activity": 1234,
    }
    for sid in ("browser-1", "browser-2"):
        consumer.sio.manager.basic_enter_room(sid, "/", source_id, eio_sid=f"eio-{sid}")

    metrics = monitor._poll_audio_streamers(time_delta=2.0)

    entry = metrics[f"web_audio_{source_id}"]
    assert entry["session_id"] == source_id
    assert entry["stats"]["audio_chunks_in"] == 90
    assert entry["rates"]["audio_chunks_in_per_sec"] == 45
    assert entry["connections"] == [
        {"target_type": "browser", "target_id": "browser-1"},
        {"target_type": "browser", "target_id": "browser-2"},
    ]
    assert entry["client_ip"] == "192.168.1.1"
    assert set(metrics) == {f"web_audio_{source_id}", "web_audio_unrelated"}
    assert metrics["web_audio_unrelated"]["stats"]["audio_chunks_in"] == 0


@pytest.mark.unit
def test_audio_streamer_exists_before_first_chunk_and_survives_without_browsers(audio_monitor):
    monitor, consumer = audio_monitor
    monitor.process_manager.processes = {"sdr-1": {"demodulators": {"receiving-123": {3: {}}}}}

    entry = monitor._poll_audio_streamers(time_delta=2.0)["web_audio_receiving-123"]

    assert entry["stats"]["audio_chunks_in"] == 0
    assert entry["connections"] == []
    assert entry["is_alive"] is True


@pytest.mark.unit
def test_audio_streamer_tracks_controller_handoff_without_resetting_source_counters(audio_monitor):
    monitor, consumer = audio_monitor
    source_id = "receiving-123"
    consumer.session_stats[source_id] = {"audio_chunks_in": 10}
    consumer.sio.manager.basic_enter_room("browser-1", "/", source_id, eio_sid="eio-browser-1")
    monitor._poll_audio_streamers(time_delta=2.0)

    consumer.sio.manager.basic_leave_room("browser-1", "/", source_id)
    consumer.sio.manager.basic_enter_room("browser-2", "/", source_id, eio_sid="eio-browser-2")
    consumer.session_stats[source_id]["audio_chunks_in"] = 16
    entry = monitor._poll_audio_streamers(time_delta=2.0)[f"web_audio_{source_id}"]

    assert entry["rates"]["audio_chunks_in_per_sec"] == 3
    assert entry["connections"] == [{"target_type": "browser", "target_id": "browser-2"}]
    assert entry["client_ip"] == "192.168.1.2"


@pytest.mark.unit
def test_audio_streamer_omits_stale_stats_but_keeps_live_detached_sources(
    audio_monitor, monkeypatch
):
    monitor, consumer = audio_monitor
    monkeypatch.setattr("monitoring.performancemonitor.SESSIONS", {})
    monitor.process_manager.processes = {"sdr-1": {"demodulators": {"receiving-live": {3: {}}}}}
    consumer.session_stats = {
        "receiving-live": {"audio_chunks_in": 10},
        "receiving-stopped": {"audio_chunks_in": 5},
    }

    metrics = monitor._poll_audio_streamers(time_delta=2.0)

    assert set(metrics) == {"web_audio_receiving-live"}
    assert metrics["web_audio_receiving-live"]["stats"]["audio_chunks_in"] == 10
    assert metrics["web_audio_receiving-live"]["connections"] == []


@pytest.mark.unit
def test_decoder_audio_source_is_visible_before_first_chunk(audio_monitor):
    monitor, _ = audio_monitor
    monitor.process_manager.processes = {
        "sdr-1": {
            "decoders": {
                "receiving-123": {3: {"audio_broadcaster": object()}},
                "iq-only": {1: {"needs_raw_iq": True}},
            }
        }
    }

    metrics = monitor._poll_audio_streamers(time_delta=2.0)

    assert metrics["web_audio_receiving-123"]["stats"]["messages_emitted"] == 0
    assert "web_audio_iq-only" not in metrics
