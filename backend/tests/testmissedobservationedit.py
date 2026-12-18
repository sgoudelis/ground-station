"""Tests for editing a missed observation onto another pass."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import observations.sync as sync_module
from crud import scheduledobservations
from db.models import Base
from handlers.entities import scheduler
from observations import helpers
from observations.constants import (
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_MISSED,
    STATUS_RUNNING,
    STATUS_SCHEDULED,
)

pytestmark = pytest.mark.unit

OBSERVATION_ID = "obs-missed"


def _pass(start_minutes, zone=True):
    """A ten minute pass that starts the given number of minutes from now."""
    start = datetime.now(timezone.utc) + timedelta(minutes=start_minutes)
    end = start + timedelta(minutes=10)
    if not zone:
        start, end = start.replace(tzinfo=None), end.replace(tzinfo=None)
    return {"event_start": start.isoformat(), "event_end": end.isoformat()}


@pytest_asyncio.fixture
async def station(monkeypatch, tmp_path):
    """The scheduler handlers, a database file and the job synchronization of the application."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'scheduler.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    for module in (scheduler, sync_module, helpers):
        monkeypatch.setattr(module, "AsyncSessionLocal", sessions)

    jobs = AsyncIOScheduler(timezone=timezone.utc)
    jobs.start(paused=True)
    executor = SimpleNamespace(
        sio=None, start_observation=AsyncMock(), stop_observation=AsyncMock()
    )
    sync = sync_module.ObservationSchedulerSync(jobs, executor)
    monkeypatch.setattr(scheduler.obs_events, "observation_sync", sync)

    yield SimpleNamespace(sessions=sessions, jobs=jobs, sync=sync)

    jobs.shutdown(wait=False)
    await asyncio.sleep(0)
    await engine.dispose()


async def _load(observation_id=OBSERVATION_ID):
    """The observation as the page receives it."""
    reply = await scheduler.get_scheduled_observations(
        None, {"observation_id": observation_id}, Mock(), "client"
    )
    return reply["data"]


async def _missed_observation(station):
    """An observation whose pass ended before it could run."""
    created = await scheduler.create_scheduled_observation(
        None,
        {
            "id": OBSERVATION_ID,
            "name": "Missed observation",
            "satellite": {"norad_id": 35933, "name": "BEESAT-1"},
            "pass": _pass(-60),
            "task_start_elevation": 0,
            "sessions": [{"sdr": {}, "tasks": []}],
        },
        Mock(),
        "client",
    )
    assert created["success"] is True
    await station.sync.sync_all_observations()
    observation = await _load()
    assert observation["status"] == STATUS_MISSED
    return observation


def _job_ids(station):
    return sorted(job.id for job in station.jobs.get_jobs())


@pytest.mark.parametrize("zone", [True, False])
async def test_missed_observation_moved_to_a_coming_pass_is_scheduled_again(station, zone):
    observation = await _missed_observation(station)

    reply = await scheduler.update_scheduled_observation(
        None, {**observation, "pass": _pass(30, zone=zone)}, Mock(), "client"
    )

    assert reply["success"] is True
    assert reply["data"]["status"] == STATUS_SCHEDULED
    assert (await _load())["status"] == STATUS_SCHEDULED
    assert _job_ids(station) == [f"obs_{OBSERVATION_ID}_start", f"obs_{OBSERVATION_ID}_stop"]


async def test_missed_observation_edited_on_its_ended_pass_stays_missed(station):
    observation = await _missed_observation(station)

    reply = await scheduler.update_scheduled_observation(
        None, {**observation, "name": "Renamed"}, Mock(), "client"
    )

    assert reply["success"] is True
    stored = await _load()
    assert stored["name"] == "Renamed"
    assert stored["status"] == STATUS_MISSED
    assert _job_ids(station) == []


@pytest.mark.parametrize("status", [STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED])
async def test_finished_observation_is_not_scheduled_again_by_an_edit(station, status):
    observation = await _missed_observation(station)
    async with station.sessions() as session:
        await scheduledobservations.update_scheduled_observation_status(
            session, OBSERVATION_ID, status
        )

    reply = await scheduler.update_scheduled_observation(
        None, {**observation, "status": status, "pass": _pass(30)}, Mock(), "client"
    )

    assert reply["success"] is True
    assert (await _load())["status"] == status
    assert _job_ids(station) == []


async def _change_status(station, status):
    async with station.sessions() as session:
        if status == STATUS_RUNNING:
            # Another client can first reschedule the missed observation, then startup
            # claims it. The original form still carries its MISSED snapshot.
            await scheduledobservations.update_scheduled_observation_status(
                session, OBSERVATION_ID, STATUS_SCHEDULED
            )
        reply = await scheduledobservations.update_scheduled_observation_status(
            session, OBSERVATION_ID, status
        )
        assert reply["success"], reply
    await station.sync.sync_observation(OBSERVATION_ID)


@pytest.mark.parametrize(
    "status", [STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED, STATUS_RUNNING]
)
@pytest.mark.parametrize("during_save", [False, True])
async def test_stale_missed_edit_cannot_overwrite_a_lifecycle_transition(
    station, monkeypatch, status, during_save
):
    stale = await _missed_observation(station)
    saved = {}

    async def change_status():
        await _change_status(station, status)
        saved["observation"] = await _load()
        saved["jobs"] = station.jobs.get_jobs()

    if during_save:
        original_edit = scheduledobservations.edit_scheduled_observation

        async def change_before_update(session, data, **kwargs):
            # The handler already read MISSED. A second connection changes it at
            # the write boundary, so an earlier status check alone is insufficient.
            await change_status()
            return await original_edit(session, data, **kwargs)

        monkeypatch.setattr(
            scheduledobservations, "edit_scheduled_observation", change_before_update
        )
    else:
        # A form opened before another client cancelled/completed the observation.
        await change_status()

    reply = await scheduler.update_scheduled_observation(
        None, {**stale, "name": "Stale edit", "pass": _pass(30)}, Mock(), "stale-client"
    )

    assert reply["success"] is False
    assert "Reload before saving" in reply["error"]
    stored = await _load()
    assert stored["status"] == status
    assert stored["name"] == saved["observation"]["name"]
    assert stored["pass"] == saved["observation"]["pass"]
    # In particular, rejecting an edit must retain a running observation's stop job.
    assert station.jobs.get_jobs() == saved["jobs"]
    if status == STATUS_RUNNING:
        assert _job_ids(station) == [f"obs_{OBSERVATION_ID}_stop"]
    else:
        assert _job_ids(station) == []


async def test_missed_observation_uses_stored_status_when_form_omits_it(station):
    observation = await _missed_observation(station)
    observation.pop("status")

    reply = await scheduler.update_scheduled_observation(
        None, {**observation, "pass": _pass(30)}, Mock(), "client"
    )

    assert reply["success"] is True
    assert (await _load())["status"] == STATUS_SCHEDULED
    assert _job_ids(station) == [f"obs_{OBSERVATION_ID}_start", f"obs_{OBSERVATION_ID}_stop"]
