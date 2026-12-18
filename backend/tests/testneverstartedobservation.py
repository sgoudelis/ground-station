"""An observation that never started is missed, not completed."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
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


async def _dispatch_start_before_status_write(station, monkeypatch):
    """Hold an actual dispatched start after its scheduled snapshot, before RUNNING."""
    executor = station.sync.executor
    read = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.get_running_loop().create_future()
    original_fetch = executor_module.fetch_scheduled_observations

    async def hold_read(*args, **kwargs):
        reply = await original_fetch(*args, **kwargs)
        read.set()
        await release.wait()
        return reply

    start_id = f"obs_{OBSERVATION}_start"

    def job_finished(event):
        if event.job_id == start_id and not finished.done():
            finished.set_result(event)

    monkeypatch.setattr(executor_module, "fetch_scheduled_observations", hold_read)
    monkeypatch.setattr(
        executor.tracker_handler,
        "start_tracker_task",
        AsyncMock(return_value={"success": True}),
    )
    monkeypatch.setattr(executor, "_requires_observation_bundle", lambda _sessions: False)
    execute = AsyncMock()
    monkeypatch.setattr(executor, "_execute_observation_session", execute)
    station.scheduler.add_listener(job_finished, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
    station.scheduler.add_job(executor.start_observation, "date", args=[OBSERVATION], id=start_id)
    return SimpleNamespace(read=read, release=release, finished=finished, execute=execute)


@pytest.mark.parametrize("winner", ["start", "sync"])
async def test_sync_and_dispatched_start_cannot_overwrite_each_other(station, monkeypatch, winner):
    stop = await _add_observation(station, remaining_seconds=20)
    executor = station.sync.executor
    stop_id = f"obs_{OBSERVATION}_stop"
    station.scheduler.add_job(
        executor.stop_observation, "date", run_date=stop, args=[OBSERVATION], id=stop_id
    )
    startup = await _dispatch_start_before_status_write(station, monkeypatch)
    try:
        await asyncio.wait_for(startup.read.wait(), 5)
        if winner == "start":
            original_clear = station.sync._clear_execution_log

            async def start_while_sync_awaits(observation_id):
                # Sync has already read SCHEDULED. Let the dispatched start commit
                # RUNNING and start its tasks before sync attempts to mark it missed.
                startup.release.set()
                await asyncio.wait_for(asyncio.shield(startup.finished), 5)
                assert (await _saved(station))["status"] == "running"
                await original_clear(observation_id)

            monkeypatch.setattr(station.sync, "_clear_execution_log", start_while_sync_awaits)

        result = await station.sync.sync_observation(OBSERVATION)
    finally:
        startup.release.set()
        started = await asyncio.wait_for(asyncio.shield(startup.finished), 5)

    assert started.exception is None
    saved = await _saved(station)
    if winner == "start":
        assert result == {"success": True, "action": "scheduled_stop"}
        assert started.retval["success"] is True
        assert saved["status"] == "running"
        assert OBSERVATION in executor._running_observations
        startup.execute.assert_awaited_once()
        stop_job = station.scheduler.get_job(stop_id)
        assert stop_job.next_run_time == stop
        assert stop_job.func == executor.stop_observation
        assert stop_job.args == (OBSERVATION,)
        assert not any("Not started" in entry["event"] for entry in saved["execution_log"])
    else:
        # A stale start must fail its RUNNING claim without opening hardware or
        # turning the successfully persisted MISSED status into FAILED.
        assert result == {"success": True, "action": "missed"}
        assert started.retval["success"] is False
        assert saved["status"] == "missed"
        assert station.scheduler.get_jobs() == []
        assert OBSERVATION not in executor._running_observations
        assert not executor._starts_in_progress
        assert not executor._starting_observations
        startup.execute.assert_not_awaited()
        executor.tracker_handler.start_tracker_task.assert_not_awaited()
        assert station.process_manager.mock_calls == []
