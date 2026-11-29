# Copyright (c) 2026 Efstratios Goudelis

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from common.constants import SocketEvents
from crud import trackingstate
from db.models import TrackingState
from hardware import lifecycle
from tracker import instances


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["rotator", "rig"])
async def test_hardware_release_broadcasts_disconnected_tracker(monkeypatch, db_session, kind):
    tracker_id = "target-4"
    state = {f"{kind}_id": "device", f"{kind}_state": "tracking"}
    manager = SimpleNamespace(
        tracking_state_name=f"satellite-tracking:{tracker_id}",
        current_tracking_state=state,
        _send_to_tracker=Mock(),
    )
    db_session.add(TrackingState(name=manager.tracking_state_name, value=state))
    await db_session.commit()

    @asynccontextmanager
    async def session():
        yield db_session

    service = SimpleNamespace(
        owners={"old-owner": {"type": "tracker", "id": tracker_id}},
        owns=lambda *_args: False,
        start=Mock(),
    )
    supervisor = SimpleNamespace(_release_rotator_ownership=Mock())
    monkeypatch.setattr(lifecycle, "AsyncSessionLocal", session)
    monkeypatch.setattr(lifecycle, "hardware", service)
    monkeypatch.setattr(lifecycle, "get_existing_tracker_manager", lambda _id: manager)
    monkeypatch.setattr(lifecycle, "get_tracker_supervisor", lambda: supervisor)
    monkeypatch.setattr(
        instances,
        "get_tracker_instances_payload",
        lambda: {
            "instances": [
                {"tracker_id": tracker_id, "tracking_state": manager.current_tracking_state}
            ]
        },
    )
    sio = SimpleNamespace(emit=AsyncMock())
    await lifecycle.start_hardware(sio)

    # A failed observation handoff can revoke control without creating an OBS slot.
    # Existing browsers must see that the previous target is now disconnected.
    await service.on_release("old-owner", kind, "device")

    expected = {**state, f"{kind}_state": "disconnected"}
    stored = await trackingstate.get_tracking_state(db_session, name=manager.tracking_state_name)
    assert stored["data"]["value"] == expected
    manager._send_to_tracker.assert_called_once_with("set_tracking_state", expected)
    if kind == "rotator":
        supervisor._release_rotator_ownership.assert_called_once_with(tracker_id)
    else:
        supervisor._release_rotator_ownership.assert_not_called()
    sio.emit.assert_awaited_once_with(
        SocketEvents.TRACKER_INSTANCES,
        {"instances": [{"tracker_id": tracker_id, "tracking_state": expected}]},
    )
