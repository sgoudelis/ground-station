"""Tests that clients cannot start tracker processes or keep setup-mode sockets at will."""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from handlers import socketauth
from handlers.entities import hardware
from handlers.entities import setup as setuphandler
from handlers.entities import tracking

logger = logging.getLogger("test")


@pytest.mark.asyncio
async def test_nudge_rotator_does_not_create_a_tracker(monkeypatch):
    monkeypatch.setattr(hardware, "get_existing_tracker_manager", lambda tracker_id: None)

    reply = await hardware.nudge_rotator(
        None, {"cmd": "nudge_up", "tracker_id": "made-up"}, logger, "sid"
    )

    assert reply["success"] is False
    assert reply["error"] == "tracker_not_available"
    # The creating lookup must not be reachable from this handler at all.
    assert not hasattr(hardware, "get_tracker_manager")


@pytest.mark.asyncio
async def test_nudge_rotator_reaches_an_existing_tracker(monkeypatch):
    manager = SimpleNamespace(send_command=Mock())
    monkeypatch.setattr(hardware, "get_existing_tracker_manager", lambda tracker_id: manager)

    reply = await hardware.nudge_rotator(
        None, {"cmd": "nudge_up", "tracker_id": "target-1"}, logger, "sid"
    )

    assert reply == {"success": True, "data": None}
    manager.send_command.assert_called_once_with("nudge_up", data=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [set(), {"target-1"}, {"target-2"}])
async def test_swap_requires_two_existing_trackers(monkeypatch, known):
    manager = SimpleNamespace(get_tracking_state=AsyncMock(return_value={}))
    monkeypatch.setattr(
        tracking,
        "get_existing_tracker_manager",
        lambda tracker_id: manager if tracker_id in known else None,
    )

    reply = await tracking.swap_target_rotators(
        None, {"tracker_a_id": "target-1", "tracker_b_id": "target-2"}, logger, "sid"
    )

    assert reply["success"] is False
    assert reply["error"] == "tracker_not_available"
    manager.get_tracking_state.assert_not_awaited()
    assert not hasattr(tracking, "get_tracker_manager")


@pytest.mark.asyncio
@pytest.mark.parametrize("tracker_id", ["made-up", "obs-123", "target-0", "target-x"])
async def test_new_trackers_must_use_a_target_slot_id(monkeypatch, tracker_id):
    update = AsyncMock()
    monkeypatch.setattr(tracking, "get_tracker_instances_payload", lambda: {"instances": []})
    monkeypatch.setattr(tracking, "update_tracking_state_with_ownership", update)

    reply = await tracking.set_tracking_state(
        None, {"tracker_id": tracker_id, "value": {}}, logger, "sid"
    )

    assert reply["success"] is False
    assert reply["error"] == "invalid_tracker_id"
    update.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_trackers_with_other_ids_can_still_be_updated(monkeypatch):
    # Observation trackers (obs-*) are created by the scheduler, not by clients.
    monkeypatch.setattr(
        tracking, "get_tracker_instances_payload", lambda: {"instances": [{"tracker_id": "obs-1"}]}
    )

    def stop_after_id_checks(operation, epoch):
        raise ValueError("reached operation validation")

    monkeypatch.setattr(tracking, "validate_external_request", stop_after_id_checks)

    reply = await tracking.set_tracking_state(
        None, {"tracker_id": "obs-1", "value": {}}, logger, "sid"
    )

    assert reply == {"success": False, "message": "reached operation validation"}


@pytest.fixture
def socket_state():
    socketauth.SOCKET_AUTH.clear()
    socketauth.SOCKET_TOKENS.clear()
    yield
    socketauth.SOCKET_AUTH.clear()
    socketauth.SOCKET_TOKENS.clear()


@pytest.mark.asyncio
async def test_setup_mode_sockets_are_disconnected_and_signed_in_ones_kept(socket_state):
    socketauth.SOCKET_AUTH.update({"wizard": {}, "bystander": {}, "user": {"user_id": "1"}})
    socketauth.SOCKET_TOKENS.update({"user": "token"})
    sio = SimpleNamespace(disconnect=AsyncMock())

    assert await socketauth.disconnect_unauthenticated_sockets(sio) == ["bystander", "wizard"]

    assert [call.args for call in sio.disconnect.await_args_list] == [("bystander",), ("wizard",)]
    assert set(socketauth.SOCKET_AUTH) == {"user"}


@pytest.fixture
def finalize_job(monkeypatch):
    """Run the setup job with its collaborators replaced; returns the sweep mock."""
    state = {"setup_required": True, "admin_ok": True}

    async def is_setup_required(force_refresh=False):
        return state["setup_required"]

    async def bootstrap_admin(**kwargs):
        if state["admin_ok"]:
            state["setup_required"] = False
        return {"success": state["admin_ok"], "error": "refused"}

    sweep = AsyncMock()
    monkeypatch.setattr(setuphandler, "_setup_finalize_state", setuphandler._new_finalize_state())
    monkeypatch.setattr(setuphandler.authsvc, "is_setup_required", is_setup_required)
    monkeypatch.setattr(setuphandler.authsvc, "bootstrap_admin", bootstrap_admin)
    monkeypatch.setattr(setuphandler, "_save_location", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(
        setuphandler.satellites, "sync_satellite_data", AsyncMock(return_value={"success": True})
    )
    monkeypatch.setattr(setuphandler, "schedule_celestial_sync_warmup_job", Mock())
    monkeypatch.setattr(setuphandler, "disconnect_unauthenticated_sockets", sweep)

    async def run(sio=None):
        payload = {
            "location": {},
            "timezone": "UTC",
            "usage": None,
            "admin": {"username": "admin", "password": "12345678"},
        }
        sio = sio or SimpleNamespace(emit=AsyncMock())
        await setuphandler._run_finalize_job(sio, payload, Mock(), "wizard", "job")
        return sio

    return SimpleNamespace(run=run, state=state, sweep=sweep)


@pytest.mark.asyncio
async def test_completed_setup_sweeps_setup_mode_sockets(finalize_job):
    sio = await finalize_job.run()

    finalize_job.sweep.assert_awaited_once_with(sio)


@pytest.mark.asyncio
async def test_wizard_gets_the_final_status_before_it_is_disconnected(
    finalize_job, socket_state, monkeypatch
):
    # Use the real sweep here, with the wizard's socket registered as it is during setup.
    monkeypatch.setattr(
        setuphandler,
        "disconnect_unauthenticated_sockets",
        socketauth.disconnect_unauthenticated_sockets,
    )
    socketauth.SOCKET_AUTH.update({"wizard": {}})
    events = []

    async def emit(event, payload, to=None):
        events.append((event, to, payload["state"]))

    async def disconnect(sid):
        events.append(("disconnect", sid, None))

    await finalize_job.run(SimpleNamespace(emit=emit, disconnect=disconnect))

    # The completed status is the last thing the wizard is sent, then its socket closes.
    assert events[-2:] == [
        (setuphandler.SOCKET_EVENT_SETUP_STATUS, "wizard", setuphandler.SETUP_STATE_COMPLETED),
        ("disconnect", "wizard", None),
    ]
    assert "wizard" not in socketauth.SOCKET_AUTH


@pytest.mark.asyncio
async def test_failed_setup_keeps_setup_mode_sockets(finalize_job):
    finalize_job.state["admin_ok"] = False

    await finalize_job.run()

    # Setup is still pending, so other clients may still need to complete it.
    finalize_job.sweep.assert_not_awaited()
