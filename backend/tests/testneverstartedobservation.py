"""An observation that never started is missed, not completed."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import observations.executor as executor_module
import observations.helpers as helpers_module
import observations.sync as sync_module
from crud.scheduledobservations import add_scheduled_observation, fetch_scheduled_observations
from db.models import Base, Satellites

OBSERVATION = "obs-never-started"
NORAD_ID = 99001


@pytest.fixture
async def station(tmp_path, monkeypatch):
    """The real scheduler, sync and executor on a database file."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'observations.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        session.add(Satellites(norad_id=NORAD_ID, name="TESTSAT"))
        await session.commit()
    for module in (sync_module, executor_module, helpers_module):
        monkeypatch.setattr(module, "AsyncSessionLocal", sessions)

    sio = AsyncMock()
    process_manager = Mock()
    executor = executor_module.ObservationExecutor(process_manager, sio)
    process_manager.reset_mock()
    scheduler = AsyncIOScheduler(timezone=timezone.utc)
    scheduler.start()
    yield SimpleNamespace(
        sync=sync_module.ObservationSchedulerSync(scheduler, executor),
        scheduler=scheduler,
        sessions=sessions,
        sio=sio,
        process_manager=process_manager,
    )
    scheduler.shutdown(wait=False)
    await engine.dispose()


async def _add_observation(station, remaining_seconds):
    """Save a pass whose start time passed two minutes ago. Returns its stop time."""
    now = datetime.now(timezone.utc)
    stop = now + timedelta(seconds=remaining_seconds)
    async with station.sessions() as session:
        reply = await add_scheduled_observation(
            session,
            {
                "id": OBSERVATION,
                "name": "Late pass",
                "satellite": {"norad_id": NORAD_ID, "name": "TESTSAT"},
                "pass": {
                    "event_start": (now - timedelta(minutes=3)).isoformat(),
                    "event_end": stop.isoformat(),
                    "peak_altitude": 40,
                },
                "task_start": (now - timedelta(minutes=2)).isoformat(),
                "task_end": stop.isoformat(),
                "sessions": [
                    {
                        "sdr": {"id": str(uuid.uuid4())},
                        "tasks": [{"type": "iq_recording", "config": {}}],
                    }
                ],
            },
        )
    assert reply["success"], reply
    return stop


async def _saved(station):
    async with station.sessions() as session:
        reply = await fetch_scheduled_observations(session, OBSERVATION)
    assert reply["success"], reply
    return reply["data"]


async def test_pass_too_short_to_start_is_never_completed(station):
    stop = await _add_observation(station, remaining_seconds=1.5)

    result = await station.sync.sync_observation(OBSERVATION)
    assert result["success"], result
    # Wait until the stop time is over. Nothing ran, so nothing may complete.
    await asyncio.sleep((stop - datetime.now(timezone.utc)).total_seconds() + 0.5)

    observation = await _saved(station)
    assert observation["status"] == "missed"
    events = [entry["event"] for entry in observation["execution_log"]]
    assert "Observation completed successfully" not in events
    assert station.process_manager.mock_calls == []


async def test_pass_too_short_to_start_is_marked_missed_at_once(station):
    await _add_observation(station, remaining_seconds=20)

    result = await station.sync.sync_observation(OBSERVATION)

    assert result == {"success": True, "action": "missed"}
    assert station.scheduler.get_jobs() == []
    observation = await _saved(station)
    assert observation["status"] == "missed"
    assert [(entry["level"], entry["event"]) for entry in observation["execution_log"]] == [
        ("warning", "Start time has passed and too little of the pass is left. Not started.")
    ]
    station.sio.emit.assert_awaited_once_with(
        "observation-status-update", {"id": OBSERVATION, "status": "missed", "error": None}
    )


async def test_full_sync_counts_it_as_missed(station):
    await _add_observation(station, remaining_seconds=20)

    result = await station.sync.sync_all_observations()

    assert result["success"], result
    assert result["stats"]["missed"] == 1
    assert result["stats"]["scheduled"] == 0
    assert result["errors"] == []
    assert (await _saved(station))["status"] == "missed"
