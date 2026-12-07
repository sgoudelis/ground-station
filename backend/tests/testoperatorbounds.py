"""Tests for limits on what a non-admin session can delete, write and keep receiving."""

import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from db.models import TrackingState
from handlers import socketauth
from handlers.entities import filebrowser, preferences, users
from hardware import lifecycle

logger = logging.getLogger("test")


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "../x", None, 5, ["x"]])
def test_validate_filename_rejects_non_entries(name):
    assert filebrowser.validate_filename(name) is False


def test_validate_filename_accepts_plain_names():
    assert filebrowser.validate_filename("NOAA-19_20260101.satdump_apt") is True
    assert filebrowser.validate_filename(".hidden") is True


def test_delete_decoded_folder_refuses_the_decoded_directory_itself(tmp_path):
    decoded = tmp_path / "decoded"
    (decoded / "pass1").mkdir(parents=True)
    (decoded / "pass1" / "image.png").write_bytes(b"x")

    assert filebrowser.delete_decoded_folder(decoded, ".", logger) is False
    assert (decoded / "pass1" / "image.png").exists()

    assert filebrowser.delete_decoded_folder(decoded, "pass1", logger) is True
    assert decoded.exists() and not (decoded / "pass1").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"name": "hardware:x", "value": {"connected": True}},
        {"name": "satellite-tracking:target-1", "value": {"norad_id": 1}},
        {"name": ["target-map-settings"], "value": {}},
        {"name": "target-map-settings", "value": "not-an-object"},
        None,
    ],
)
async def test_set_map_settings_rejects_other_rows(monkeypatch, payload):
    store = AsyncMock()
    monkeypatch.setattr(preferences.crud.preferences, "set_map_settings", store)

    reply = await preferences.set_map_settings(None, payload, logger, "sid")

    assert reply["success"] is False
    store.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_map_settings_stores_only_name_and_value(monkeypatch):
    store = AsyncMock(return_value={"success": True, "data": {}, "error": None})
    monkeypatch.setattr(preferences.crud.preferences, "set_map_settings", store)
    monkeypatch.setattr(preferences, "get_all_tracker_managers", lambda: {})

    reply = await preferences.set_map_settings(
        None,
        {"name": "earth-view-map-settings", "value": {"zoom": 3}, "id": "forged"},
        logger,
        "sid",
    )

    assert reply["success"] is True
    assert store.await_args.args[1] == {"name": "earth-view-map-settings", "value": {"zoom": 3}}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["hardware:rotator:1", "orbital-sync-state", {"a": 1}, None])
async def test_get_map_settings_rejects_other_rows(monkeypatch, name):
    fetch = AsyncMock()
    monkeypatch.setattr(preferences.crud.preferences, "get_map_settings", fetch)

    reply = await preferences.get_map_settings(None, name, logger, "sid")

    assert reply["success"] is False
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_hardware_survives_malformed_state_rows(monkeypatch, db_session):
    db_session.add_all(
        [
            TrackingState(name="hardware:x", value={"connected": True}),
            TrackingState(name="hardware:camera:1", value={"connected": True}),
            TrackingState(name="hardware:rig:2", value=["connected"]),
        ]
    )
    await db_session.commit()

    @asynccontextmanager
    async def session():
        yield db_session

    service = SimpleNamespace(start=Mock(), call=AsyncMock())
    monkeypatch.setattr(lifecycle, "AsyncSessionLocal", session)
    monkeypatch.setattr(lifecycle, "hardware", service)

    await lifecycle.start_hardware(SimpleNamespace(emit=AsyncMock()))

    service.start.assert_called_once()
    service.call.assert_not_awaited()


@pytest.fixture
def socket_state():
    socketauth.SOCKET_AUTH.clear()
    socketauth.SOCKET_TOKENS.clear()
    yield
    socketauth.SOCKET_AUTH.clear()
    socketauth.SOCKET_TOKENS.clear()


@pytest.mark.asyncio
async def test_disconnect_revoked_sockets_drops_only_invalid_sessions(monkeypatch, socket_state):
    socketauth.SOCKET_TOKENS.update({"live": "good", "stale": "revoked"})
    socketauth.SOCKET_AUTH.update({"live": {"user_id": "1"}, "stale": {"user_id": "2"}})

    async def authenticate(token, touch_last_seen=True):
        # An idle sweep must not count as user activity.
        assert touch_last_seen is False
        return {"user_id": "1"} if token == "good" else None

    monkeypatch.setattr(socketauth.authsvc, "authenticate_token", authenticate)
    sio = SimpleNamespace(disconnect=AsyncMock())

    assert await socketauth.disconnect_revoked_sockets(sio) == ["stale"]

    sio.disconnect.assert_awaited_once_with("stale")
    assert set(socketauth.SOCKET_TOKENS) == {"live"}
    assert set(socketauth.SOCKET_AUTH) == {"live"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler, service, payload",
    [
        ("update_user", "update_user", {"user_id": "u1", "is_active": False}),
        ("reset_user_password", "reset_user_password", {"user_id": "u1", "password": "x"}),
        ("delete_user", "delete_user", {"user_id": "u1"}),
    ],
)
async def test_account_changes_sweep_open_sockets(monkeypatch, handler, service, payload):
    monkeypatch.setattr(users, "_admin_user_id", lambda: "admin")
    monkeypatch.setattr(users.authsvc, service, AsyncMock(return_value={"success": True}))
    sweep = AsyncMock()
    monkeypatch.setattr(users, "disconnect_revoked_sockets", sweep)
    sio = object()

    reply = await getattr(users, handler)(sio, payload, logger, "sid")

    assert reply == {"success": True}
    sweep.assert_awaited_once_with(sio)
