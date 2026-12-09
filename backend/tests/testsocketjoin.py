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
import pytest
import socketio
import uvicorn

from handlers.socketauth import close_sessions_that_never_join

JOIN_TIMEOUT = 0.3
CLOSED = (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED)


@asynccontextmanager
async def _running_server(accept_connects: bool):
    """Serve a Socket.IO server on a loopback port and yield its WebSocket URL."""
    sio = socketio.AsyncServer(async_mode="asgi")

    @sio.on("connect")
    async def _connect(sid, environ, auth=None):
        return accept_connects

    close_sessions_that_never_join(sio, timeout=JOIN_TIMEOUT)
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
async def test_polling_session_that_joins_nothing_is_closed():
    async with _running_server(accept_connects=True) as url, aiohttp.ClientSession() as http:
        polling_url = url.replace("transport=websocket", "transport=polling")
        async with http.get(polling_url) as handshake:
            # The handshake reply is an open packet: "0" followed by JSON with the sid.
            session_id = (await handshake.text()).split('"sid":"')[1].split('"')[0]

        await asyncio.sleep(JOIN_TIMEOUT * 3)

        async with http.post(f"{polling_url}&sid={session_id}", data='42["x","y"]') as reply:
            assert reply.status == 400
