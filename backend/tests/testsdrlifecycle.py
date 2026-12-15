# Copyright (c) 2026 Efstratios Goudelis

import asyncio
import json
import logging
import multiprocessing
import os
import queue
import signal
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest
import socketio

from common.events import EventBroker
from common.sharediqqueue import MIN_SHARED_BYTES, SharedIQQueue, create_memory
from fft import processor
from pipeline.orchestration import processlifecycle
from pipeline.orchestration.processlifecycle import ProcessLifecycleManager


class _SocketServer:
    def __init__(self):
        self.emitted = []

    async def emit(self, *_args, **_kwargs):
        self.emitted.append((_args, _kwargs))

    async def leave_room(self, *_args, **_kwargs):
        return None


class _Manager:
    def stop_demodulator(self, *_args, **_kwargs):
        return None

    def stop_recorder(self, *_args, **_kwargs):
        return None

    def stop_decoder(self, *_args, **_kwargs):
        return None


class _Broadcaster:
    def stop(self):
        return None

    def join(self, timeout=None):
        return timeout


class _StoppedProcess:
    pid = 42

    def is_alive(self):
        return False


@pytest.mark.asyncio
async def test_decoded_library_refresh_coalesces_bursts_and_keeps_final_packets(monkeypatch):
    manager = _new_manager()
    manager.decoded_library_refresh_seconds = 0
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def refresh(_sio):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            started.set()
            await release.wait()

    monkeypatch.setattr(processlifecycle, "refresh_file_browser_library", refresh)
    for _ in range(100):
        manager._schedule_decoded_library_refresh()
    task = manager._decoded_library_task
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        # A packet arriving during a scan must be included in a subsequent scan.
        for _ in range(100):
            manager._schedule_decoded_library_refresh()
        assert manager._decoded_library_task is task
        assert calls == [1]
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=1)
    assert calls == [1, 2]
    assert manager._decoded_library_task is None

    # An idle worker can be restarted for a later decoding session.
    manager._schedule_decoded_library_refresh()
    await asyncio.wait_for(manager._decoded_library_task, timeout=1)
    assert calls == [1, 2, 3]


@pytest.mark.asyncio
async def test_fft_queue_does_not_wait_for_a_decoded_library_scan(monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    async def refresh(_sio):
        started.set()
        await release.wait()

    monkeypatch.setattr(processlifecycle, "refresh_file_browser_library", refresh)
    messages = queue.Queue()
    messages.put(
        {
            "type": "decoder-output",
            "decoder_type": "radiosonde",
            "session_id": "viewer",
            "output": {"filepath": "sonde/packet.bin"},
        }
    )
    messages.put({"type": "fft_data", "data": b"fft"})
    messages.put({"type": "terminated"})
    process_info = {
        "process": _StoppedProcess(),
        "fft_process": None,
        "data_queue": messages,
        "stop_event": asyncio.Event(),
        "clients": {"viewer"},
        "iq_broadcaster": _Broadcaster(),
    }
    manager = _new_manager({"sdr-1": process_info})
    manager.decoded_library_refresh_seconds = 0
    emitted = []

    async def emit(event, payload, **_kwargs):
        emitted.append((event, payload))
        if event == "file_browser_state":
            # Let the scan begin and block before the queue reads its FFT frame.
            await asyncio.wait_for(started.wait(), timeout=1)

    manager.sio.emit = emit
    try:
        await asyncio.wait_for(manager._monitor_data_queue("sdr-1", 42), timeout=1)
        assert ("sdr-fft-data", {"data": b"fft"}) in emitted
        assert not release.is_set()
        assert any(event == "decoder-data" for event, _payload in emitted)
    finally:
        # Even a stopped SDR must finish publishing its last saved packet.
        release.set()
        if manager._decoded_library_task is not None:
            await asyncio.wait_for(manager._decoded_library_task, timeout=1)


def _new_manager(processes=None):
    basic_manager = _Manager()
    return ProcessLifecycleManager(
        processes if processes is not None else {},
        _SocketServer(),
        basic_manager,
        basic_manager,
        basic_manager,
    )


def _tuning_manager():
    info = {
        "config": {"center_freq": 145e6, "sample_rate": 2e6, "config_epoch": "worker"},
        "config_queue": queue.Queue(),
        "data_queue": queue.Queue(),
        "worker_config_ack": True,
        "decoders": {"viewer": {1: {"config": {}}, 2: {"config": {}}}},
    }
    manager = _new_manager({"radio": info})
    manager.demodulator_manager.flush_all_demodulator_queues = Mock()
    return manager, info


def _startable_manager(monkeypatch):
    manager = _new_manager()
    manager.sio.enter_room = AsyncMock()
    manager._create_ready_waiter = Mock(return_value=None)
    manager._wait_until_sdr_ready = AsyncMock()
    manager._monitor_data_queue = AsyncMock()
    monkeypatch.setattr(processlifecycle, "_load_soapy_worker_process", Mock(return_value=Mock()))
    monkeypatch.setattr(processlifecycle.multiprocessing, "Queue", queue.Queue)
    monkeypatch.setattr(
        processlifecycle.multiprocessing, "Process", Mock(return_value=Mock(pid=42))
    )
    monkeypatch.setattr(processlifecycle, "IQBroadcaster", Mock())
    return manager


def _remote_device():
    return {
        "id": "radio",
        "type": "soapysdrremote",
        "driver": "rtlsdr",
        "host": "radio.example.org",
        "port": 55132,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", [None, "udp", "tcp"])
async def test_new_remote_stream_uses_saved_transport_instead_of_tuning_payload(
    monkeypatch, protocol
):
    manager = _startable_manager(monkeypatch)
    device = _remote_device()
    if protocol is not None:
        device["stream_protocol"] = protocol

    # This shared startup path is used by browser sessions and observations.
    await manager._start_sdr_process(
        device, {"stream_protocol": "tcp" if protocol != "tcp" else "udp"}, "viewer"
    )
    info = manager.processes["radio"]
    assert info["config_queue"].get_nowait()["stream_protocol"] == (protocol or "udp")
    assert info["config"]["stream_protocol"] == (protocol or "udp")
    await asyncio.sleep(0)  # Drain the mocked queue-monitor task.


@pytest.mark.asyncio
async def test_a_new_sdr_passes_its_samples_through_shared_memory(monkeypatch):
    manager = _startable_manager(monkeypatch)

    await manager._start_sdr_process(_remote_device(), {}, "viewer")

    info = manager.processes["radio"]
    assert isinstance(info["iq_queue_fft"], SharedIQQueue)
    assert isinstance(info["iq_queue_demod"], SharedIQQueue)
    await asyncio.sleep(0)  # Drain the mocked queue-monitor task.


@pytest.mark.asyncio
async def test_tuning_burst_restarts_decoders_once_after_latest_hardware_ack():
    manager, info = _tuning_manager()
    manager._restart_decoder_async = AsyncMock()
    for sequence in range(1, 21):
        await manager.update_configuration(
            "radio",
            {
                "center_freq": 145e6 + sequence * 1e6,
                "config_request": {"origin": "browser", "sequence": sequence},
            },
        )
    await info["config_restart_task"]
    manager._restart_decoder_async.assert_not_awaited()
    assert info["pending_decoder_restart"] == 20
    # An intermediate acknowledgement cannot restart against the final target.
    info["applied_config_revision"] = 19
    manager._schedule_config_decoder_restart("radio", info)
    await info["config_restart_task"]
    manager._restart_decoder_async.assert_not_awaited()
    info["applied_config_revision"] = 20
    manager._schedule_config_decoder_restart("radio", info)
    await info["config_restart_task"]
    assert manager._restart_decoder_async.await_count == 2
    assert info["pending_decoder_restart"] is None


@pytest.mark.asyncio
async def test_new_tunes_during_restart_are_serialized_and_coalesced():
    manager, info = _tuning_manager()
    info["decoders"]["viewer"].pop(2)
    started, release = asyncio.Event(), asyncio.Event()
    frequencies = []

    async def restart(*_args):
        frequencies.append(info["config"]["center_freq"])
        if len(frequencies) == 1:
            started.set()
            await release.wait()

    manager._restart_decoder_async = restart
    await manager.update_configuration("radio", {"center_freq": 146e6})
    info["applied_config_revision"] = 1
    task = info["config_restart_task"]
    try:
        await asyncio.wait_for(started.wait(), 1)
        for frequency in (147e6, 148e6, 149e6):
            await manager.update_configuration("radio", {"center_freq": frequency})
        assert info["config_restart_task"] is task
        info["applied_config_revision"] = 4
    finally:
        release.set()
        await asyncio.wait_for(task, 1)
    assert frequencies == [146e6, 149e6]


@pytest.mark.asyncio
async def test_stale_requests_do_not_retune_and_fft_flush_preserves_control_events():
    manager, info = _tuning_manager()
    manager._restart_decoder_async = AsyncMock()
    control = {"type": "config-applied", "config_revision": 1}
    output = {"type": "decoder-output", "output": {"filepath": "packet.bin"}}
    for message in ({"type": "fft_data", "data": b"stale"}, control, output):
        info["data_queue"].put(message)
    await manager.update_configuration(
        "radio",
        {
            "center_freq": 147e6,
            "config_request": {"origin": "browser", "sequence": 2},
        },
    )
    await manager.update_configuration(
        "radio",
        {
            "center_freq": 146e6,
            "config_request": {"origin": "browser", "sequence": 1},
        },
    )
    assert info["config"]["center_freq"] == 147e6
    assert info["config_queue"].qsize() == 1
    assert list(info["data_queue"].queue) == [control, output]
    info["stopping"] = True
    await info["config_restart_task"]
    manager._restart_decoder_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_decoder_stopped_while_waiting_for_restart_is_not_resurrected():
    manager, info = _tuning_manager()
    manager.decoder_manager._restart_decoder = Mock()
    lock = asyncio.Lock()
    await lock.acquire()
    manager._restart_locks[("radio", "viewer", 1)] = lock
    task = asyncio.create_task(manager._restart_decoder_async("radio", "viewer", 1, "retune"))
    await asyncio.sleep(0)
    info["decoders"]["viewer"].pop(1)
    lock.release()
    await task
    manager.decoder_manager._restart_decoder.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_revision", [1, 2])
async def test_worker_failure_only_reconciles_the_latest_tune(failed_revision):
    manager, info = _tuning_manager()
    info.update(
        {
            "process": _StoppedProcess(),
            "fft_process": None,
            "stop_event": asyncio.Event(),
            "clients": {"viewer"},
            "iq_broadcaster": _Broadcaster(),
            "decoders": {},
            "config_revision": 2,
            "pending_decoder_restart": 2,
        }
    )
    request = {"origin": "controller", "sequence": 12}
    info["config"].update(
        {
            "config_revision": 2,
            "center_freq": 147e6,
            "offset_freq": 10e6,
            "config_request": request,
        }
    )
    info["data_queue"].put(
        {
            "type": "config-failed",
            "config_revision": failed_revision,
            "measured_config": {"center_freq": 145e6, "offset_freq": 5e6},
            "receiver_status": {"frequency_hz": 150e6},
            "message": "Device rejected tune",
        }
    )
    info["data_queue"].put({"type": "terminated"})
    await asyncio.wait_for(manager._monitor_data_queue("radio", 42), 1)
    configs = [args[1] for args, _kwargs in manager.sio.emitted if args[0] == "sdr-config"]
    if failed_revision == 2:
        assert configs[0]["center_freq"] == 145e6
        assert configs[0]["offset_freq"] == 5e6
        assert configs[0]["receiver_status"] == {"frequency_hz": 150e6}
        assert configs[0]["config_request"] == request
        assert configs[0]["config_revision"] == 3
        assert info["config"]["offset_freq"] == 5e6
        assert info["receiver_status"] == {"frequency_hz": 150e6}
        assert any(
            args[0] == "sdr-config" and kwargs == {"room": "radio"}
            for args, kwargs in manager.sio.emitted
        )
        assert info["pending_decoder_restart"] is None
    else:
        assert configs == []
        assert info["config"]["center_freq"] == 147e6
        assert info["config"]["offset_freq"] == 10e6
        assert "receiver_status" not in info


@pytest.mark.asyncio
async def test_hardware_acknowledgement_wakes_pending_decoder_restart():
    manager, info = _tuning_manager()
    info.update(
        {
            "process": _StoppedProcess(),
            "fft_process": None,
            "stop_event": asyncio.Event(),
            "clients": {"viewer"},
            "iq_broadcaster": _Broadcaster(),
            "decoders": {},
            "pending_decoder_restart": 2,
        }
    )
    manager._schedule_config_decoder_restart = Mock()
    info["data_queue"].put({"type": "config-applied", "config_revision": 2})
    info["data_queue"].put({"type": "terminated"})
    await asyncio.wait_for(manager._monitor_data_queue("radio", 42), 1)
    assert info["applied_config_revision"] == 2
    manager._schedule_config_decoder_restart.assert_called_once_with("radio", info)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message_type,status_key", [("bandwidth", "bandwidth_status"), ("receiver", "receiver_status")]
)
async def test_hardware_readback_is_cached_and_broadcast_to_sdr_room(message_type, status_key):
    status = {"mode": "auto", "sample_rate": 4e6, "actual_hz": 5e6}
    messages = queue.Queue()
    messages.put({"type": message_type, "sdr_id": "radio", "status": status})
    messages.put({"type": "terminated"})
    process_info = {
        "process": _StoppedProcess(),
        "fft_process": None,
        "data_queue": messages,
        "stop_event": asyncio.Event(),
        "clients": {"viewer"},
        "iq_broadcaster": _Broadcaster(),
    }
    manager = _new_manager({"radio": process_info})

    await asyncio.wait_for(manager._monitor_data_queue("radio", 42), timeout=1)

    assert process_info[status_key] == status
    assert (
        ("sdr-status", {"sdr_id": "radio", status_key: status}),
        {"room": "radio"},
    ) in manager.sio.emitted


@pytest.mark.asyncio
async def test_sdr_readiness_requires_stream_activation_and_samples(monkeypatch):
    broker = EventBroker()
    subscription = broker.subscribe("station-token", ["station:read"])
    monkeypatch.setattr(processlifecycle, "public_events", broker)
    manager = _new_manager()
    process_info = {
        "streaming_started": False,
        "worker_stats": {"samples_read": 0},
        "ready_waiters": [],
    }

    ready = manager._create_ready_waiter(process_info)
    process_info["streaming_started"] = True
    manager._resolve_ready_waiters("sdr-1", process_info)
    assert ready.done() is False
    assert subscription.queue.empty()

    process_info["worker_stats"] = {"samples_read": 1024}
    manager._resolve_ready_waiters("sdr-1", process_info)

    assert await ready == {"success": True}
    assert process_info["startup_ready"] is True
    assert subscription.queue.get_nowait() == ("sdr.streaming.started", {"sdr_id": "sdr-1"})
    manager._resolve_ready_waiters("sdr-1", process_info)
    assert subscription.queue.empty()


@pytest.mark.asyncio
async def test_sdr_stop_event_waits_for_last_client(monkeypatch):
    broker = EventBroker()
    subscription = broker.subscribe("station-token", ["station:read"])
    monkeypatch.setattr(processlifecycle, "public_events", broker)
    process_info = {
        "clients": {"first", "second"},
        "process": _StoppedProcess(),
        "stop_event": asyncio.Event(),
        "iq_broadcaster": _Broadcaster(),
        "event_streaming_started": True,
    }
    manager = _new_manager({"sdr-1": process_info})

    await manager.stop_sdr_process("sdr-1", "first")
    assert subscription.queue.empty()
    assert "sdr-1" in manager.processes

    await manager.stop_sdr_process("sdr-1", "second")
    assert subscription.queue.get_nowait() == ("sdr.streaming.stopped", {"sdr_id": "sdr-1"})
    assert "sdr-1" not in manager.processes


@pytest.mark.asyncio
async def test_sdr_readiness_propagates_worker_error():
    manager = _new_manager()
    process_info = {
        "streaming_started": True,
        "worker_stats": {"samples_read": 0},
        "ready_waiters": [],
    }
    ready = manager._create_ready_waiter(process_info)

    manager._fail_ready_waiters(process_info, "device open failed")

    with pytest.raises(RuntimeError, match="device open failed"):
        await manager._wait_until_sdr_ready("sdr-1", process_info, ready)


@pytest.mark.asyncio
async def test_sdr_readiness_timeout_reports_last_native_receiver_error():
    manager = _new_manager()
    manager.sdr_ready_timeout_seconds = 0.001
    process_info = {
        "worker_stats": {
            "samples_read": 0,
            "last_read_error": "SoapySDR readStream: STREAM_ERROR (code -2)",
        },
        "ready_waiters": [],
    }
    ready = manager._create_ready_waiter(process_info)

    with pytest.raises(
        RuntimeError, match=r"last receiver error: SoapySDR readStream: STREAM_ERROR \(code -2\)"
    ):
        await manager._wait_until_sdr_ready("sdr-1", process_info, ready)


@pytest.mark.asyncio
async def test_worker_error_uses_pending_start_reply_and_notifies_other_viewers():
    messages = queue.Queue()
    messages.put({"type": "error", "message": "AIRSPY_ERROR_NOT_FOUND (code -5)"})
    messages.put({"type": "terminated"})
    process_info = {
        "process": _StoppedProcess(),
        "fft_process": None,
        "data_queue": messages,
        "stop_event": asyncio.Event(),
        "clients": {"starter", "viewer"},
        "iq_broadcaster": _Broadcaster(),
        "streaming_started": False,
        "startup_ready": False,
        "ready_waiters": [],
        "worker_stats": {"samples_read": 0},
        "failure_reported": False,
    }
    socket = _SocketServer()
    manager = _new_manager({"sdr-1": process_info})
    manager.sio = socket
    ready = manager._create_ready_waiter(process_info, "starter")

    await manager._monitor_data_queue("sdr-1", expected_process_pid=42)

    with pytest.raises(RuntimeError, match="AIRSPY_ERROR_NOT_FOUND"):
        await manager._wait_until_sdr_ready("sdr-1", process_info, ready)
    errors = [(args, kwargs) for args, kwargs in socket.emitted if args[0] == "sdr-error"]
    assert errors == [
        (
            ("sdr-error", {"message": "SDR error: AIRSPY_ERROR_NOT_FOUND (code -5)"}),
            {"room": "viewer"},
        )
    ]


async def _server_with_viewers(count):
    """A real Socket.IO server with ``count`` viewers in the SDR's room.

    Sending to a room makes a task per viewer and waits for them, so every emit lets
    other tasks run. Only the transport is replaced, to record what each viewer is sent.
    """
    server = socketio.AsyncServer(async_mode="asgi")
    sent = []

    async def record(eio_sid, eio_packet):
        sent.append((eio_sid, eio_packet.data))

    server._send_eio_packet = record
    viewers = []
    for index in range(count):
        sid = await server.manager.connect(f"eio-{index}", "/")
        await server.enter_room(sid, "sdr-1")
        viewers.append(sid)
    return server, viewers, sent


def _statuses(sent):
    """The sdr-status payloads each viewer was sent, by engine.io session."""
    statuses = {}
    for eio_sid, data in sent:
        event, *payload = json.loads(data[data.index("[") :])
        if event == "sdr-status":
            statuses.setdefault(eio_sid, []).extend(payload)
    return statuses


def _terminated_worker(clients):
    messages = queue.Queue()
    messages.put({"type": "terminated", "message": "SDR configuration rejected"})
    return {
        "process": _StoppedProcess(),
        "fft_process": None,
        "data_queue": messages,
        "stop_event": asyncio.Event(),
        "clients": set(clients),
        "iq_broadcaster": _Broadcaster(),
        "streaming_started": False,
        "startup_ready": False,
        "ready_waiters": [],
        "worker_stats": {"samples_read": 0},
        "failure_reported": False,
    }


@pytest.mark.asyncio
async def test_a_failed_start_stops_cleanly_while_its_client_leaves(caplog):
    server, (starter,), sent = await _server_with_viewers(1)
    process_info = _terminated_worker({starter})
    processes = {"sdr-1": process_info}
    manager = _new_manager(processes)
    manager.sio = server
    ready = manager._create_ready_waiter(process_info, starter)

    async def start():
        # What _start_sdr_process does when the worker it waits for fails.
        try:
            await manager._wait_until_sdr_ready("sdr-1", process_info, ready)
        except Exception:
            await manager.stop_sdr_process("sdr-1", starter)
            raise

    starting = asyncio.create_task(start())
    with caplog.at_level(logging.ERROR, logger="process-lifecycle"):
        await asyncio.wait_for(manager._monitor_data_queue("sdr-1", expected_process_pid=42), 1)
        with pytest.raises(RuntimeError, match="SDR configuration rejected"):
            await asyncio.wait_for(starting, 1)

    # The start request has the error. The client leaving during the notice raised
    # "Set changed size during iteration" in the monitor before.
    assert [record.getMessage() for record in caplog.records] == []
    assert _statuses(sent) == {"eio-0": [{"streaming": False}]}
    assert "sdr-1" not in processes


@pytest.mark.asyncio
async def test_every_viewer_is_told_once_that_the_worker_stopped():
    server, viewers, sent = await _server_with_viewers(3)
    manager = _new_manager({"sdr-1": _terminated_worker(viewers)})
    manager.sio = server
    # The stop that follows sends its own notice to the viewers it detaches. Only the
    # monitor's notice is counted here.
    manager.stop_sdr_process = AsyncMock()

    await asyncio.wait_for(manager._monitor_data_queue("sdr-1", expected_process_pid=42), 1)

    # Before, the room was sent the notice once per client, so each viewer had three.
    assert _statuses(sent) == {f"eio-{index}": [{"streaming": False}] for index in range(3)}
    manager.stop_sdr_process.assert_awaited_once_with("sdr-1")


def test_decoder_error_status_is_logged(caplog):
    manager = _new_manager()

    with caplog.at_level(logging.ERROR, logger="process-lifecycle"):
        manager._log_decoder_error_status(
            {
                "status": "error",
                "decoder_type": "aprs",
                "session_id": "session-1",
                "vfo": 2,
                "info": {"error": "GNU Radio filter binding failed"},
            }
        )

    assert "Decoder aprs failed for session session-1 VFO 2" in caplog.text
    assert "GNU Radio filter binding failed" in caplog.text


def test_exited_decoder_process_is_logged_once(caplog):
    class _FailedDecoder:
        exitcode = 1

        @staticmethod
        def is_alive():
            return False

    process_info = {
        "decoders": {
            "session-1": {
                2: {
                    "instance": _FailedDecoder(),
                    "decoder_type": "APRSDecoder",
                }
            }
        }
    }
    manager = _new_manager()

    with caplog.at_level(logging.ERROR, logger="process-lifecycle"):
        manager._log_exited_decoder_processes("sdr-1", process_info)
        manager._log_exited_decoder_processes("sdr-1", process_info)

    assert caplog.text.count("Decoder APRSDecoder failed") == 1
    assert "exit code 1" in caplog.text


@pytest.mark.asyncio
async def test_active_internal_session_receives_worker_failure(monkeypatch):
    broker = EventBroker()
    subscription = broker.subscribe("station-token", ["station:read"])
    monkeypatch.setattr(processlifecycle, "public_events", broker)
    messages = queue.Queue()
    messages.put({"type": "error", "message": "USB transfer failed"})
    messages.put({"type": "terminated"})
    stop_event = asyncio.Event()
    process_info = {
        "process": _StoppedProcess(),
        "fft_process": None,
        "data_queue": messages,
        "stop_event": stop_event,
        "clients": {"internal:obs-1:sdr-1"},
        "iq_broadcaster": _Broadcaster(),
        "streaming_started": True,
        "startup_ready": True,
        "event_streaming_started": True,
        "ready_waiters": [],
        "worker_stats": {"samples_read": 1024},
        "failure_reported": False,
    }
    processes = {"sdr-1": process_info}
    manager = _new_manager(processes)
    failures = []

    async def _record_failure(sdr_id, clients, message):
        failures.append((sdr_id, clients, message))

    manager.set_sdr_failure_handler(_record_failure)
    await manager._monitor_data_queue("sdr-1", expected_process_pid=42)
    await asyncio.sleep(0)

    assert failures == [("sdr-1", {"internal:obs-1:sdr-1"}, "USB transfer failed")]
    assert "sdr-1" not in processes
    assert subscription.queue.get_nowait() == ("sdr.streaming.stopped", {"sdr_id": "sdr-1"})


@pytest.mark.asyncio
async def test_continuous_receiver_rejects_configuration():
    manager, info = _tuning_manager()
    info["continuous_observation_id"] = "continuous"
    with pytest.raises(ValueError, match="Stop the continuous"):
        await manager.update_configuration("radio", {"center_freq": 100e6})
    assert info["config"]["center_freq"] == 145e6
    assert info["config_queue"].empty()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller,force", [("browser", False), ("browser", True), ("internal:pass", False)]
)
async def test_continuous_receiver_cannot_be_taken_over(caller, force):
    info = {
        "clients": {"internal:continuous-definition"},
        "continuous_observation_id": "definition",
        "process": Mock(is_alive=Mock(return_value=True)),
    }
    manager = _new_manager({"radio": info})
    manager._start_sdr_process = AsyncMock()
    with pytest.raises(processlifecycle.SdrStartConflict):
        await manager.start_sdr_process(
            {"id": "radio", "type": "rtlsdrusbv3"}, {}, caller, force_takeover=force
        )
    manager._start_sdr_process.assert_not_awaited()


@pytest.mark.asyncio
async def test_continuous_start_does_not_preempt_existing_receiver():
    info = {"clients": {"browser"}, "process": Mock(is_alive=Mock(return_value=True))}
    manager = _new_manager({"radio": info})
    manager._start_sdr_process = AsyncMock()
    with pytest.raises(processlifecycle.SdrStartConflict):
        await manager.start_sdr_process(
            {"id": "radio", "type": "rtlsdrusbv3"},
            {"continuous_observation_id": "definition"},
            "internal:continuous-definition",
        )
    manager._start_sdr_process.assert_not_awaited()


class _LiveProcess:
    """A worker that only exits when it is killed."""

    pid = 42

    def __init__(self):
        self.killed = False

    def is_alive(self):
        return not self.killed

    def join(self, timeout=None):
        return None

    def kill(self):
        self.killed = True


@pytest.mark.asyncio
async def test_failed_teardown_still_releases_the_receiver(monkeypatch):
    broker = EventBroker()
    subscription = broker.subscribe("station-token", ["station:read"])
    monkeypatch.setattr(processlifecycle, "public_events", broker)
    broadcaster = _Broadcaster()
    broadcaster.stop = Mock(side_effect=RuntimeError("broadcaster is broken"))
    worker = _LiveProcess()
    process_info = {
        "clients": set(),
        "process": worker,
        "stop_event": asyncio.Event(),
        "iq_broadcaster": broadcaster,
        "event_streaming_started": True,
    }
    manager = _new_manager({"sdr-1": process_info})

    with pytest.raises(RuntimeError, match="broadcaster is broken"):
        await manager.stop_sdr_process("sdr-1")

    # A leftover entry marked as stopping blocks every later start of this SDR.
    assert "sdr-1" not in manager.processes
    assert process_info["stop_event"].is_set()
    assert worker.killed
    assert subscription.queue.get_nowait() == ("sdr.streaming.stopped", {"sdr_id": "sdr-1"})


def test_stall_is_measured_from_the_last_sample_progress(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(processlifecycle.time, "monotonic", lambda: clock[0])
    manager = _new_manager()
    manager.sdr_stall_timeout_seconds = 30.0
    info = {
        "startup_ready": True,
        "stop_event": asyncio.Event(),
        "worker_stats": {"samples_read": 1024},
    }

    assert manager._stream_stall_message("sdr-1", info) is None
    clock[0] += 29.0
    assert manager._stream_stall_message("sdr-1", info) is None
    # New samples restart the timer.
    info["worker_stats"] = {"samples_read": 2048, "last_read_error": "TIMEOUT (code -1)"}
    clock[0] += 29.0
    assert manager._stream_stall_message("sdr-1", info) is None
    clock[0] += 30.0
    message = manager._stream_stall_message("sdr-1", info)
    assert "stopped delivering samples for 30 seconds" in message
    assert "TIMEOUT (code -1)" in message

    # A stream that is being stopped on purpose is not a failure.
    info["stop_event"].set()
    assert manager._stream_stall_message("sdr-1", info) is None


@pytest.mark.asyncio
async def test_stalled_stream_fails_the_owning_observation_and_stops_the_worker():
    stop_event = asyncio.Event()
    # The worker stays alive and silent, like a receiver that was unplugged.
    worker = Mock(pid=42, is_alive=lambda: not stop_event.is_set())
    process_info = {
        "process": worker,
        "fft_process": None,
        "data_queue": queue.Queue(),
        "stop_event": stop_event,
        "clients": {"internal:obs-1:sdr-1"},
        "iq_broadcaster": _Broadcaster(),
        "streaming_started": True,
        "startup_ready": True,
        "ready_waiters": [],
        "worker_stats": {"samples_read": 1024},
        "failure_reported": False,
    }
    processes = {"sdr-1": process_info}
    manager = _new_manager(processes)
    manager.sdr_stall_timeout_seconds = 0.1
    failures = []

    async def _record_failure(sdr_id, clients, message):
        failures.append((sdr_id, clients, message))

    manager.set_sdr_failure_handler(_record_failure)
    await asyncio.wait_for(manager._monitor_data_queue("sdr-1", expected_process_pid=42), 5)

    assert [(sdr_id, clients) for sdr_id, clients, _ in failures] == [
        ("sdr-1", {"internal:obs-1:sdr-1"})
    ]
    assert "stopped delivering samples" in failures[0][2]
    assert "sdr-1" not in processes
    assert stop_event.is_set()
    errors = [args for args, _ in manager.sio.emitted if args[0] == "sdr-error"]
    assert errors and "stopped delivering samples" in errors[0][1]["message"]


@pytest.mark.asyncio
async def test_exited_fft_processor_is_reported_once_without_failing_the_receiver():
    stop_event = asyncio.Event()
    process_info = {
        "process": Mock(pid=42, is_alive=lambda: True),
        "fft_process": Mock(is_alive=lambda: False, exitcode=-11),
        "data_queue": queue.Queue(),
        "stop_event": stop_event,
        "clients": {"viewer"},
        "iq_broadcaster": _Broadcaster(),
        "streaming_started": True,
        "ready_waiters": [],
    }
    processes = {"sdr-1": process_info}
    manager = _new_manager(processes)

    monitor = asyncio.create_task(manager._monitor_data_queue("sdr-1", expected_process_pid=42))
    await asyncio.sleep(0.2)

    errors = [args[1]["message"] for args, _ in manager.sio.emitted if args[0] == "sdr-error"]
    assert len(errors) == 1
    assert "exit code -11" in errors[0]
    # Decoders keep their IQ feed, so the receiver itself stays up.
    assert "sdr-1" in processes and not monitor.done()

    processes.pop("sdr-1")
    await asyncio.wait_for(monitor, 2)


def test_fft_output_is_dropped_only_while_the_parent_is_behind():
    backlog = Mock()
    backlog.qsize.return_value = processor.FFT_OUTPUT_BACKLOG_LIMIT
    assert processor._output_backlogged(backlog)
    backlog.qsize.return_value = processor.FFT_OUTPUT_BACKLOG_LIMIT - 1
    assert not processor._output_backlogged(backlog)
    # Platforms that cannot measure the queue keep sending every frame.
    backlog.qsize.side_effect = NotImplementedError
    assert not processor._output_backlogged(backlog)


def _write_one_chunk_and_wait(iq_queue, done):
    iq_queue.put({"samples": np.ones(MIN_SHARED_BYTES // 8, dtype=np.complex64)})
    done.wait(10)


def _stopped_sdr(**queues):
    return {
        "clients": set(),
        "process": _StoppedProcess(),
        "stop_event": asyncio.Event(),
        "iq_broadcaster": _Broadcaster(),
        **queues,
    }


def _rings_mapped():
    """The inodes of the rings this process has mapped."""
    with open("/proc/self/maps") as maps:
        return {
            int(fields[4])
            for fields in (line.split() for line in maps)
            if len(fields) > 5 and fields[5].startswith("/memfd:gsiq")
        }


@pytest.mark.asyncio
@pytest.mark.skipif(create_memory is None, reason="rings need memfd and /proc")
async def test_stopping_an_sdr_lets_go_of_the_shared_memory_of_a_killed_worker():
    queues = {"iq_queue_fft": SharedIQQueue(maxsize=3), "iq_queue_demod": SharedIQQueue(maxsize=3)}
    done = multiprocessing.Event()
    writers = [
        multiprocessing.Process(target=_write_one_chunk_and_wait, args=(iq_queue, done))
        for iq_queue in queues.values()
    ]
    for writer in writers:
        writer.start()
    # This process reads both queues, as the broadcaster and a retune flush do.
    for iq_queue in queues.values():
        iq_queue.get(timeout=5)
    for writer in writers:
        os.kill(writer.pid, signal.SIGKILL)
        writer.join(5)
    rings = {
        attachment.inode
        for iq_queue in queues.values()
        for attachment in iq_queue._attached.values()
    }
    # Each ring outlives its worker while this process still maps it.
    assert len(rings) == 2 and rings <= _rings_mapped()
    manager = _new_manager({"sdr-1": _stopped_sdr(**queues)})

    await manager.stop_sdr_process("sdr-1")

    assert not rings & _rings_mapped()


@pytest.mark.asyncio
async def test_a_failure_to_release_shared_memory_does_not_stop_the_teardown(caplog):
    iq_queue = SharedIQQueue(maxsize=3)
    iq_queue.release_shared_memory = Mock(side_effect=OSError("busy"))
    manager = _new_manager({"sdr-1": _stopped_sdr(iq_queue_fft=iq_queue)})

    with caplog.at_level(logging.ERROR):
        await manager.stop_sdr_process("sdr-1")

    assert "sdr-1" not in manager.processes
    # Only the queue that failed is reported. The missing demod queue is skipped.
    failures = [r.getMessage() for r in caplog.records if "shared memory" in r.getMessage()]
    assert failures == ["Failed to release the shared memory of iq_queue_fft for SDR sdr-1"]
