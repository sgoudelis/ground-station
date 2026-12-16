"""Deleting a monitored satellite with its observations stops the one that is running."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from crud.monitoredsatellites import add_monitored_satellite, mark_observation_as_generated
from crud.scheduledobservations import add_scheduled_observation
from db.models import MonitoredSatellites, Satellites, ScheduledObservations
from handlers.entities import scheduler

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
    "case", ["delete observations", "keep observations", "no observations", "delete fails"]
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
    assert result["success"] is True
    assert satellites == ["other"]
    if case == "keep observations":
        assert (cancelled, removed) == ([], [])
        assert observations == ["next-pass", "other-pass", "running-pass"]
    else:
        assert cancelled == ([] if case == "no observations" else ["running-pass"])
        assert removed == own
        assert observations == ["other-pass"]
