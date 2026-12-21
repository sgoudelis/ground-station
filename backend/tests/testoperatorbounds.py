"""Tests for limits on what a non-admin session can delete, write and keep receiving."""

import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import OperationalError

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


def _open_sockets():
    """Two users: u1 with a browser socket and a token socket, u2 with one browser socket."""
    socketauth.SOCKET_TOKENS.update({"other": "u2-session", "tab": "u1-session", "api": "u1-pat"})
    socketauth.SOCKET_AUTH.update(
        {"other": {"user_id": "u2"}, "tab": {"user_id": "u1"}, "api": {"user_id": "u1"}}
    )


def _fail_session_reads(monkeypatch):
    """Make every session lookup fail, as a database read error would."""

    async def authenticate(token, touch_last_seen=True):
        raise OperationalError("select", {}, Exception("disk I/O error"))

    monkeypatch.setattr(users.authsvc, "authenticate_token", authenticate)


@pytest.mark.asyncio
async def test_logout_disconnects_only_the_revoked_session(monkeypatch, socket_state):
    _open_sockets()
    _fail_session_reads(monkeypatch)
    sio = SimpleNamespace(disconnect=AsyncMock())

    assert await socketauth.disconnect_session_sockets(sio, "u1-session") == ["tab"]

    sio.disconnect.assert_awaited_once_with("tab")
    assert set(socketauth.SOCKET_TOKENS) == {"other", "api"}
    assert set(socketauth.SOCKET_AUTH) == {"other", "api"}


@pytest.mark.asyncio
async def test_user_cleanup_closes_every_socket_of_that_user(socket_state):
    _open_sockets()
    # The first socket refuses to close; the second must still be closed.
    sio = SimpleNamespace(disconnect=AsyncMock(side_effect=[RuntimeError("gone"), None]))

    assert await socketauth.disconnect_user_sockets(sio, "u1") == ["tab", "api"]

    assert [call.args[0] for call in sio.disconnect.await_args_list] == ["tab", "api"]
    assert set(socketauth.SOCKET_AUTH) == {"other"}


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [None, "", "nobody"])
async def test_socket_cleanup_without_a_match_closes_nothing(socket_state, target):
    _open_sockets()
    sio = SimpleNamespace(disconnect=AsyncMock())

    assert await socketauth.disconnect_session_sockets(sio, target) == []
    assert await socketauth.disconnect_user_sockets(sio, target) == []

    sio.disconnect.assert_not_awaited()
    assert len(socketauth.SOCKET_AUTH) == 3


ACCOUNT_CHANGES = [
    ("update_user", {"user_id": "u1", "is_active": False}, {"id": "u1", "is_active": False}),
    ("reset_user_password", {"user_id": "u1", "password": "x"}, {"id": "u1", "is_active": True}),
    ("unlink_user_identity", {"user_id": "u1"}, {"id": "u1", "is_active": True}),
    ("delete_user", {"user_id": "u1"}, {"id": "u1", "username": "one"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("handler, payload, data", ACCOUNT_CHANGES)
async def test_unrelated_session_cannot_block_account_change_cleanup(
    monkeypatch, socket_state, handler, payload, data
):
    _open_sockets()
    # The unrelated user's socket is listed first and its session cannot be read.
    _fail_session_reads(monkeypatch)
    monkeypatch.setattr(users, "_admin_user_id", lambda: "admin")
    result = {"success": True, "data": data}
    monkeypatch.setattr(users.authsvc, handler, AsyncMock(return_value=result))
    sio = SimpleNamespace(disconnect=AsyncMock())

    reply = await getattr(users, handler)(sio, payload, logger, "sid")

    assert reply == result
    assert [call.args[0] for call in sio.disconnect.await_args_list] == ["tab", "api"]
    assert set(socketauth.SOCKET_AUTH) == {"other"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler, payload, result",
    [
        # A role change keeps the user signed in.
        (
            "update_user",
            {"user_id": "u1", "role": "admin"},
            {"success": True, "data": {"id": "u1", "is_active": True}},
        ),
        ("update_user", {"user_id": "u1"}, {"success": False, "error": "User not found."}),
        ("delete_user", {"user_id": "u1"}, {"success": False, "error": "User not found."}),
    ],
)
async def test_account_change_that_locks_nobody_out_keeps_sockets(
    monkeypatch, socket_state, handler, payload, result
):
    _open_sockets()
    monkeypatch.setattr(users, "_admin_user_id", lambda: "admin")
    monkeypatch.setattr(users.authsvc, handler, AsyncMock(return_value=result))
    sio = SimpleNamespace(disconnect=AsyncMock())

    assert await getattr(users, handler)(sio, payload, logger, "sid") == result

    sio.disconnect.assert_not_awaited()
    assert len(socketauth.SOCKET_AUTH) == 3
