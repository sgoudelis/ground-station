# Copyright (c) 2026 Efstratios Goudelis

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import Request

from handlers import socketauth
from server import startup


def _streaming_request(body: bytes) -> Request:
    """Build a minimal ASGI request whose body is delivered as one upload chunk."""
    consumed = False

    async def receive():
        nonlocal consumed
        if consumed:
            return {"type": "http.disconnect"}
        consumed = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(
        {
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "path": "/api/database/restore",
            "query_string": b"drop_tables=false",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        },
        receive=receive,
    )


@pytest.mark.asyncio
async def test_database_restore_streams_upload_to_temporary_file(monkeypatch):
    observed = {}

    async def _require_admin(request, **kwargs):
        del request
        observed["auth"] = kwargs
        return {"role": "admin"}

    async def _restore_from_file(sio, sql_path: Path, drop_tables, logger):
        del sio, logger
        observed["path"] = sql_path
        observed["content"] = sql_path.read_text()
        observed["drop_tables"] = drop_tables
        return {"success": True, "tables_created": 1, "rows_inserted": 1}

    monkeypatch.setattr(startup, "_require_request_auth", _require_admin)
    monkeypatch.setattr(startup, "restore_full_backup_file", _restore_from_file)

    response = await startup.restore_database_backup(
        _streaming_request(b"CREATE TABLE example (id INTEGER);")
    )

    assert response["success"] is True
    assert observed["auth"] == {"require_auth": True, "require_admin": True}
    assert observed["content"] == "CREATE TABLE example (id INTEGER);"
    assert observed["drop_tables"] is False
    assert not observed["path"].exists()


def _auth_request(chunks, headers=()) -> Request:
    """Build a sign-in request whose body arrives in the given chunks."""
    pending = list(chunks)
    delivered = []

    async def receive():
        if not pending:
            return {"type": "http.disconnect"}
        chunk = pending.pop(0)
        delivered.append(chunk)
        return {"type": "http.request", "body": chunk, "more_body": bool(pending)}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "path": "/api/auth/login",
            "query_string": b"",
            "headers": list(headers),
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        },
        receive=receive,
    )
    request.state.delivered = delivered
    return request


@pytest.mark.asyncio
async def test_auth_payload_is_read_from_a_small_body():
    request = _auth_request([b'{"username": "ad', b'min", "password": "secret"}'])

    payload = await startup._read_auth_payload(request)

    assert payload == {"username": "admin", "password": "secret"}


@pytest.mark.asyncio
async def test_auth_payload_rejects_a_declared_oversized_body_without_reading_it():
    oversized = startup.AUTH_REQUEST_MAX_BODY_BYTES + 1
    request = _auth_request(
        [b"x" * oversized], headers=[(b"content-length", str(oversized).encode())]
    )

    with pytest.raises(startup.HTTPException) as error:
        await startup._read_auth_payload(request)

    assert error.value.status_code == 413
    assert request.state.delivered == []


@pytest.mark.asyncio
async def test_auth_payload_stops_reading_a_chunked_body_at_the_limit():
    # No Content-Length, as with a chunked upload: only the stream can enforce the limit.
    chunk = b"x" * 4096
    chunks = [chunk] * (startup.AUTH_REQUEST_MAX_BODY_BYTES // len(chunk) + 50)
    request = _auth_request(chunks)

    with pytest.raises(startup.HTTPException) as error:
        await startup._read_auth_payload(request)

    assert error.value.status_code == 413
    assert len(request.state.delivered) == startup.AUTH_REQUEST_MAX_BODY_BYTES // len(chunk) + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b"not json", b"[1, 2]", b'"text"'])
async def test_auth_payload_rejects_a_body_that_is_not_a_json_object(body):
    request = _auth_request([body])

    with pytest.raises(startup.HTTPException) as error:
        await startup._read_auth_payload(request)

    assert error.value.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [startup.auth_login, startup.setup_admin])
async def test_auth_routes_refuse_an_oversized_body(route):
    oversized = startup.AUTH_REQUEST_MAX_BODY_BYTES + 1
    request = _auth_request([b"x" * oversized])
    response = startup.Response()

    with pytest.raises(startup.HTTPException) as error:
        await route(request, response)

    assert error.value.status_code == 413


@pytest.fixture
def setup_sockets(monkeypatch):
    """Two sockets accepted during setup and one signed-in socket; returns the sio mock."""
    monkeypatch.setattr(socketauth, "SOCKET_AUTH", {"setup-a": {}, "setup-b": {}, "user": {}})
    monkeypatch.setattr(socketauth, "SOCKET_TOKENS", {"user": "token"})
    sio = SimpleNamespace(disconnect=AsyncMock())
    monkeypatch.setattr(startup, "sio", sio)
    return sio


@pytest.mark.asyncio
async def test_admin_recovery_over_http_disconnects_every_setup_socket(monkeypatch, setup_sockets):
    bootstrap = AsyncMock(return_value={"success": True, "user": {"username": "admin"}})
    monkeypatch.setattr(startup.authsvc, "bootstrap_admin", bootstrap)
    request = _auth_request([b'{"username": "admin", "password": "password123"}'])

    reply = await startup.setup_admin(request, startup.Response())

    assert reply == {"success": True, "user": {"username": "admin"}}
    # The result travels over HTTP, so no setup socket is kept; signed-in sockets stay.
    assert sorted(call.args[0] for call in setup_sockets.disconnect.await_args_list) == [
        "setup-a",
        "setup-b",
    ]
    assert set(socketauth.SOCKET_AUTH) == {"user"}


@pytest.mark.asyncio
async def test_failed_admin_recovery_leaves_setup_sockets_connected(monkeypatch, setup_sockets):
    bootstrap = AsyncMock(return_value={"success": False, "error": "Password is too short."})
    monkeypatch.setattr(startup.authsvc, "bootstrap_admin", bootstrap)
    request = _auth_request([b'{"username": "admin", "password": "short"}'])
    response = startup.Response()

    with pytest.raises(startup.HTTPException) as error:
        await startup.setup_admin(request, response)

    assert error.value.status_code == 400
    setup_sockets.disconnect.assert_not_awaited()
    assert set(socketauth.SOCKET_AUTH) == {"setup-a", "setup-b", "user"}
