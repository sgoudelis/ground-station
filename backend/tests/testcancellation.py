# Copyright (c) 2026 Efstratios Goudelis

import asyncio
import queue
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from audio.deepgramtranscriptionworker import DeepgramTranscriptionWorker
from server.sessionsnapshot import start_session_runtime_emitter
from server.systeminfo import start_system_info_emitter
from tracker import logic

pytestmark = pytest.mark.unit


async def _cancel_and_wait(task):
    await asyncio.sleep(0.05)  # let the loop reach its sleep
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("start", [start_system_info_emitter, start_session_runtime_emitter])
async def test_cancelled_emitter_finishes_as_cancelled(start):
    sio = MagicMock(emit=AsyncMock())
    background_tasks = set()

    task = start(sio, background_tasks)
    await _cancel_and_wait(task)

    assert task in background_tasks
    assert task.cancelled()


async def test_cancelled_deepgram_keepalive_finishes_as_cancelled():
    worker = DeepgramTranscriptionWorker(
        transcription_queue=queue.Queue(),
        sio=None,
        loop=asyncio.get_running_loop(),
        api_key="test-key",
        session_id="test-session",
        vfo_number=1,
    )
    worker.websocket = MagicMock(send=AsyncMock(), close=AsyncMock())
    worker.connected = True
    worker.keepalive_task = asyncio.create_task(worker._keepalive_loop())
    keepalive = worker.keepalive_task
    await asyncio.sleep(0)

    # _disconnect() cancels the keepalive, waits for it, then closes the socket.
    await worker._disconnect()

    assert keepalive.cancelled()
    assert worker.websocket is None
    assert worker.keepalive_task is None


def _tracker(interval_ms, monkeypatch):
    monkeypatch.setattr(logic, "args", SimpleNamespace(track_interval_ms=interval_ms))
    tracker = logic.SatelliteTracker(queue.Queue(), queue.Queue(), tracker_id="target-1")
    tracker.stop_event = threading.Event()
    return tracker


async def test_tracking_cycle_cancelled_during_shutdown_finishes_as_cancelled(monkeypatch):
    tracker = _tracker(1, monkeypatch)
    tracker.input_tracking_state = {"rotator_id": "none", "rig_id": "none"}
    in_cycle = asyncio.Event()

    async def slow_state_changes(_changes):
        # Shutdown sets the stop event and cancels the task while a cycle runs.
        tracker.stop_event.set()
        in_cycle.set()
        await asyncio.sleep(10)

    tracker.state_manager.process_state_changes = slow_state_changes
    task = asyncio.create_task(tracker.run())
    await asyncio.wait_for(in_cycle.wait(), timeout=2)
    task.cancel()
    await asyncio.wait({task}, timeout=2)

    assert task.done()
    assert task.cancelled()


async def test_idle_tracker_still_waits_between_cycles_and_stops(monkeypatch):
    tracker = _tracker(50, monkeypatch)
    # No target: every cycle ends early, before the work it would pace.
    tracker.input_tracking_state = None
    task = asyncio.create_task(tracker.run())
    await asyncio.sleep(0.3)
    tracker.stop_event.set()
    await asyncio.wait_for(task, timeout=2)

    # About 6 cycles at 50 ms; a loop that skipped the wait would run thousands.
    assert 1 <= tracker.stats["tracking_cycles"] <= 20
