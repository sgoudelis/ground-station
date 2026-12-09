"""Transport sessions that never join a namespace are closed.

These run a real server and real WebSocket clients: the point is that the
connection is gone, not that the server asked for it to be closed.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from typing import Optional

import aiohttp
import engineio
import pytest
import socketio
import uvicorn

from handlers import socketauth
from handlers.socketauth import close_sessions_that_never_join

JOIN_TIMEOUT = 0.3
CLOSED = (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED)


@asynccontextmanager
async def _running_server(
    accept_connects: bool, decide_after: float = 0.0, plain_handler: bool = False, watchers=None
):
    """Serve a Socket.IO server on a loopback port and yield its WebSocket URL."""
    sio = socketio.AsyncServer(async_mode="asgi")

    if plain_handler:

        @sio.on("connect")
        def _plain_connect(sid, environ, auth=None):
            return accept_connects

    else:

        @sio.on("connect")
        async def _connect(sid, environ, auth=None):
            # A login check that takes this long, such as a slow database.
            await asyncio.sleep(decide_after)
            return accept_connects

    # A namespace with event handlers but no connect handler accepts every connect.
    sio.on("x", lambda sid, data: None, namespace="/open")

    watcher = close_sessions_that_never_join(sio, timeout=JOIN_TIMEOUT)
    if watchers is not None:
        watchers.append(watcher)
    config = uvicorn.Config(
        socketio.ASGIApp(sio), host="127.0.0.1", port=0, log_level="error", lifespan="off"
    )
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}/socket.io/?EIO=4&transport=websocket"
    finally:
        server.should_exit = True
        await serving


async def _seconds_until_closed(ws, limit: float) -> Optional[float]:
    """How long the server took to close the WebSocket, or None if it stayed open."""
    started = time.monotonic()
    while time.monotonic() - started < limit:
        try:
            message = await asyncio.wait_for(ws.receive(), timeout=0.1)
        except asyncio.TimeoutError:
            continue
        if message.type in CLOSED:
            return time.monotonic() - started
        if message.data == "2":
            # Answer pings, as a client that wants to stay connected would.
            await ws.send_str("3")
    return None


async def _send_frames(ws) -> None:
    """Keep sending event frames; raises once the connection is gone."""
    for _ in range(50):
        await ws.send_str('42["x","' + "A" * 65536 + '"]')
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_connection_that_joins_nothing_is_closed():
    async with _running_server(accept_connects=True) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()  # transport handshake; no Socket.IO connect follows

            assert await _seconds_until_closed(ws, limit=5.0) is not None


@pytest.mark.asyncio
async def test_connection_whose_connect_is_refused_is_closed():
    async with _running_server(accept_connects=False) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()
            await ws.send_str("40")
            refusal = await ws.receive()
            assert refusal.data.startswith("44")

            assert await _seconds_until_closed(ws, limit=5.0) is not None


@pytest.mark.asyncio
async def test_closed_connection_stops_accepting_frames():
    async with _running_server(accept_connects=False) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()
            assert await _seconds_until_closed(ws, limit=5.0) is not None

            with pytest.raises((ConnectionError, aiohttp.ClientError)):
                await _send_frames(ws)


@pytest.mark.asyncio
async def test_connection_that_joined_stays_open():
    async with _running_server(accept_connects=True) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()
            await ws.send_str("40")
            accepted = await ws.receive()
            assert accepted.data.startswith("40")

            assert await _seconds_until_closed(ws, limit=JOIN_TIMEOUT * 4) is None


@pytest.mark.asyncio
async def test_connection_refused_after_the_timeout_is_closed():
    async with _running_server(
        accept_connects=False, decide_after=JOIN_TIMEOUT * 2
    ) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()
            await ws.send_str("40")
            # The namespace is registered while the login is checked, so at the
            # timeout this connection looks joined. Then the login is refused.
            refusal = await ws.receive()
            assert refusal.data.startswith("44")

            assert await _seconds_until_closed(ws, limit=5.0) is not None


@pytest.mark.asyncio
async def test_connection_accepted_after_the_timeout_stays_open():
    async with _running_server(
        accept_connects=True, decide_after=JOIN_TIMEOUT * 2
    ) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()
            await ws.send_str("40")
            accepted = await ws.receive()
            assert accepted.data.startswith("40")

            assert await _seconds_until_closed(ws, limit=JOIN_TIMEOUT * 4) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", [True, False], ids=["accepted", "refused"])
async def test_plain_connect_handler_is_followed_too(accept):
    async with _running_server(
        accept_connects=accept, plain_handler=True
    ) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()
            await ws.send_str("40")
            await ws.receive()

            closed_after = await _seconds_until_closed(ws, limit=JOIN_TIMEOUT * 4)
            assert (closed_after is None) == accept


@pytest.mark.asyncio
async def test_connection_that_joined_a_namespace_without_connect_handler_stays_open():
    async with _running_server(accept_connects=False) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()
            await ws.send_str("40/open,")
            accepted = await ws.receive()
            assert accepted.data.startswith("40/open,")

            assert await _seconds_until_closed(ws, limit=JOIN_TIMEOUT * 4) is None


@pytest.mark.asyncio
async def test_client_that_leaves_during_its_login_leaves_no_record():
    watchers = []
    async with _running_server(
        accept_connects=True, decide_after=JOIN_TIMEOUT, watchers=watchers
    ) as url, aiohttp.ClientSession() as http:
        # Over polling each request is handled on its own, so a close can arrive
        # while the connect sent before it is still being checked.
        polling_url = url.replace("transport=websocket", "transport=polling")
        async with http.get(polling_url) as handshake:
            session_id = (await handshake.text()).split('"sid":"')[1].split('"')[0]
        session_url = f"{polling_url}&sid={session_id}"
        login = asyncio.create_task(http.post(session_url, data="40"))
        deadline = time.monotonic() + 5.0
        while not watchers[0].deciding:
            assert time.monotonic() < deadline, "The login never started"
            await asyncio.sleep(0.01)
        async with http.post(session_url, data="1") as leaving:
            assert leaving.status == 200
        (await login).release()

        assert watchers[0].accepted == set()
        assert watchers[0].deciding == {}


@pytest.mark.asyncio
async def test_failure_to_close_a_session_does_not_break_the_check(monkeypatch):
    async def refuse_to_close(self, *args, **kwargs):
        raise RuntimeError("close failed")

    monkeypatch.setattr(engineio.async_socket.AsyncSocket, "close", refuse_to_close)
    async with _running_server(accept_connects=False) as url, aiohttp.ClientSession() as http:
        async with http.ws_connect(url) as ws:
            await ws.receive()
            checks = list(socketauth._join_checks)
            assert checks

            # The check ends normally instead of failing with the error.
            await asyncio.wait_for(asyncio.gather(*checks), timeout=5.0)


@pytest.mark.asyncio
async def test_polling_session_that_joins_nothing_is_closed():
    async with _running_server(accept_connects=True) as url, aiohttp.ClientSession() as http:
        polling_url = url.replace("transport=websocket", "transport=polling")
        async with http.get(polling_url) as handshake:
            # The handshake reply is an open packet: "0" followed by JSON with the sid.
            session_id = (await handshake.text()).split('"sid":"')[1].split('"')[0]

        await asyncio.sleep(JOIN_TIMEOUT * 3)

        async with http.post(f"{polling_url}&sid={session_id}", data='42["x","y"]') as reply:
            assert reply.status == 400
