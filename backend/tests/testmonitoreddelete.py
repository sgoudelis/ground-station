"""Deleting a monitored satellite with its observations stops the one that is running."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from crud import scheduledobservations
from crud.monitoredsatellites import add_monitored_satellite, mark_observation_as_generated
from crud.scheduledobservations import add_scheduled_observation
from db.models import MonitoredSatellites, Satellites, ScheduledObservations
from handlers.entities import scheduler
from tests.test_observation_executor import _StartBench

pytestmark = pytest.mark.unit


def _observation(observation_id, norad_id):
    return {
        "id": observation_id,
        "name": "Generated pass",
        "satellite": {"norad_id": norad_id, "name": f"Satellite {norad_id}"},
        "pass": {
            "event_start": "2026-01-01T12:00:00Z",
            "event_end": "2026-01-01T12:10:00Z",
            "peak_altitude": 40,
        },
        "sessions": [],
    }


async def _monitored(db_session, monitored_id, norad_id, observation_ids):
    db_session.add(Satellites(norad_id=norad_id, name=f"Satellite {norad_id}"))
    await db_session.commit()
    await add_monitored_satellite(
        db_session,
        {
            "id": monitored_id,
            "enabled": True,
            "satellite": {"norad_id": norad_id, "name": f"Satellite {norad_id}"},
            "min_elevation": 10,
            "task_start_elevation": 10,
            "lookahead_hours": 24,
            "sessions": [],
        },
    )
    for observation_id in observation_ids:
        await add_scheduled_observation(db_session, _observation(observation_id, norad_id))
        await mark_observation_as_generated(db_session, observation_id, monitored_id)


async def _ids(db_session, column):
    return sorted((await db_session.execute(select(column))).scalars().all())


@pytest.mark.parametrize(
    "case",
    ["delete observations", "keep observations", "no observations", "delete fails", "cancel fails"],
)
async def test_deleting_a_monitored_satellite_cancels_its_running_observation(
    db_session, monkeypatch, case
):
    own = [] if case == "no observations" else ["next-pass", "running-pass"]
    await _monitored(db_session, "monitored", 25544, own)
    # Another satellite's passes are not touched.
    await _monitored(db_session, "other", 25545, ["other-pass"])
    for observation_id in ("running-pass", "other-pass"):
        observation = await db_session.get(ScheduledObservations, observation_id)
        if observation:
            observation.status = "running"
    await db_session.commit()

    @asynccontextmanager
    async def session_context():
        yield db_session

    executor = SimpleNamespace(cancel_observation=AsyncMock(return_value={"success": True}))
    sync = SimpleNamespace(executor=executor, remove_observation=AsyncMock())
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", session_context)
    monkeypatch.setattr(scheduler.obs_events, "observation_sync", sync)
    monkeypatch.setattr(scheduler, "emit_scheduled_observations_changed", AsyncMock())
    if case == "delete fails":
        failure = {"success": False, "error": "database is locked"}
        monkeypatch.setattr(
            scheduler.crud_observations,
            "delete_scheduled_observations",
            AsyncMock(return_value=failure),
        )
    elif case == "cancel fails":
        executor.cancel_observation.return_value = {"success": False, "error": "cleanup failed"}

    result = await scheduler.delete_monitored_satellites(
        None,
        {"ids": ["monitored"], "deleteObservations": case != "keep observations"},
        Mock(),
        "client",
    )

    satellites = await _ids(db_session, MonitoredSatellites.id)
    observations = await _ids(db_session, ScheduledObservations.id)
    removed = sorted(call.args[0] for call in sync.remove_observation.await_args_list)
    cancelled = [call.args[0] for call in executor.cancel_observation.await_args_list]
    if case == "delete fails":
        # Nothing is deleted, so the satellite still has the passes it generated.
        assert result == {"success": False, "data": None, "error": "database is locked"}
        assert satellites == ["monitored", "other"]
        return
    if case == "cancel fails":
        assert result == {"success": False, "error": "cleanup failed"}
        assert satellites == ["monitored", "other"]
        assert observations == ["next-pass", "other-pass", "running-pass"]
        return
    assert result["success"] is True
    assert satellites == ["other"]
    if case == "keep observations":
        assert (cancelled, removed) == ([], [])
        assert observations == ["next-pass", "other-pass", "running-pass"]
    else:
        assert sorted(cancelled) == own
        assert removed == own
        assert observations == ["other-pass"]
        assert result["data"]["deleted_observations"] == len(own)


@pytest.mark.parametrize("failure", [None, "status", "session"])
async def test_monitored_delete_waits_for_startup_rollback(
    db_session, monkeypatch, tmp_path, failure
):
    bench = _StartBench(monkeypatch, tmp_path, hold="session" if failure == "session" else None)
    await _monitored(db_session, "monitored", 25544, ["obs-1"])
    row = await db_session.get(ScheduledObservations, "obs-1")
    row.sessions = bench.observation["sessions"]
    await db_session.commit()
    writing_running, allow_running, stop_requested = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )

    @asynccontextmanager
    async def session_context():
        yield db_session

    async def update_status(_sio, observation_id, status, *args):
        if status == "running" and failure != "session":
            writing_running.set()
            await allow_running.wait()
        result = await scheduledobservations.update_scheduled_observation_status(
            db_session, observation_id, status
        )
        return result["success"]

    original_request = bench.executor._request_stop

    def request_stop(observation_id, status):
        startup = original_request(observation_id, status)
        if startup is not None:
            stop_requested.set()
        return startup

    async def fail_finalization(*args):
        return False

    async def fail_session_cleanup(*args):
        raise RuntimeError("receiver cleanup failed")

    monkeypatch.setattr(bench.executor, "_request_stop", request_stop)
    monkeypatch.setattr(bench.module, "AsyncSessionLocal", session_context)
    monkeypatch.setattr(
        bench.module,
        "fetch_scheduled_observations",
        scheduledobservations.fetch_scheduled_observations,
    )
    monkeypatch.setattr(bench.module, "update_observation_status", update_status)
    monkeypatch.setattr(scheduler, "AsyncSessionLocal", session_context)
    monkeypatch.setattr(scheduler, "emit_scheduled_observations_changed", AsyncMock())
    monkeypatch.setattr(
        scheduler.obs_events,
        "observation_sync",
        SimpleNamespace(executor=bench.executor, remove_observation=AsyncMock()),
    )
    start = asyncio.create_task(bench.executor.start_observation("obs-1"))
    reached = bench.reached if failure == "session" else writing_running
    await asyncio.wait_for(reached.wait(), 2)
    deleting = asyncio.create_task(
        scheduler.delete_monitored_satellites(
            None, {"ids": ["monitored"], "deleteObservations": True}, Mock(), "client"
        )
    )
    await asyncio.wait_for(stop_requested.wait(), 2)
    # Acknowledging a request is not enough to delete its durable configuration.
    assert not deleting.done()
    assert await db_session.get(ScheduledObservations, "obs-1") is not None
    if failure == "status":
        monkeypatch.setattr(bench.module, "update_observation_status", fail_finalization)
    elif failure == "session":
        monkeypatch.setattr(bench.executor, "_stop_observation_session", fail_session_cleanup)
    allow_running.set()
    bench.release.set()
    assert (await asyncio.wait_for(start, 2))["success"] is False
    result = await asyncio.wait_for(deleting, 2)

    assert result["success"] is (failure is None)
    assert (await db_session.get(ScheduledObservations, "obs-1") is not None) is (
        failure is not None
    )
    assert (await db_session.get(MonitoredSatellites, "monitored") is not None) is (
        failure is not None
    )
    assert bench.started == (["sdr-1"] if failure == "session" else [])
    if failure == "session":
        # A previous attempt already persisted CANCELLED. Runtime ownership still
        # requires cleanup on retry; terminal status must not bypass the executor.
        assert "obs-1" in bench.executor._running_observations
        retried = await scheduler.delete_monitored_satellites(
            None, {"ids": ["monitored"], "deleteObservations": True}, Mock(), "client"
        )
        assert retried["success"] is True
        assert bench.stop_task_calls == [1]
        assert await db_session.get(ScheduledObservations, "obs-1") is None
