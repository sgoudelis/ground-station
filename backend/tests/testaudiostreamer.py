"""A send that fails is logged.

The streamer schedules each send on the event loop and does not wait for it, so without
a log line a failure shows only in its statistics. The server encodes a message when a
client is there to receive it, so these run the real streamer, a real Socket.IO server
and a real client.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import time
from contextlib import asynccontextmanager

import numpy as np
import socketio
import uvicorn

from audio.audiostreamer import WebAudioStreamer
from vfos.state import VFOManager

SESSION = "audio-streamer-test"


def message(power):
    """An audio message as a demodulator queues it, with this power reading."""
    return {
        "session_id": SESSION,
        "vfo_number": 1,
        "audio": np.zeros(256, dtype=np.float32),
        "rf_power_db": power,
    }


def reports(caplog):
    """The streamer's error lines, as (session, error, count)."""
    return [
        record.args
        for record in caplog.records
        if record.name == "audio-streamer" and record.levelno >= logging.ERROR
    ]


async def until(condition):
    deadline = time.monotonic() + 10
    while not condition() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert condition()


@asynccontextmanager
async def connected_client(sio):
    """Serve ``sio`` on a loopback port and yield what a client in the session's room receives."""

    @sio.on("connect")
    async def _connect(sid, environ, auth=None):
        await sio.enter_room(sid, SESSION)

    config = uvicorn.Config(
        socketio.ASGIApp(sio), host="127.0.0.1", port=0, log_level="error", lifespan="off"
    )
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())
    received: list = []
    client = socketio.AsyncClient(reconnection=False)
    client.on("audio-data", received.append)
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        await client.connect(f"http://127.0.0.1:{port}", transports=["websocket"])
        yield received
    finally:
        await client.disconnect()
        server.should_exit = True
        await serving


@asynccontextmanager
async def running_streamer(sio):
    """Run the streamer for an active VFO and yield it with its queue."""
    playback: queue.Queue = queue.Queue()
    streamer = WebAudioStreamer(playback, sio, asyncio.get_running_loop())
    manager = VFOManager()
    manager.update_vfo_state(SESSION, 1, modulation="FM", active=True)
    streamer.start()
    try:
        yield streamer, playback
    finally:
        streamer.stop()
        await asyncio.to_thread(streamer.join, 5)
        manager.clear_session_vfos(SESSION)


async def test_a_send_that_fails_is_logged_and_the_next_message_still_arrives(caplog):
    sio = socketio.AsyncServer(async_mode="asgi")
    with caplog.at_level(logging.ERROR, logger="audio-streamer"):
        async with connected_client(sio) as received, running_streamer(sio) as (streamer, playback):
            # The server cannot encode a NumPy number.
            playback.put(message(np.float32(-20.0)))
            await until(lambda: streamer.stats["emit_errors"] == 1)
            playback.put(message(-20.0))
            await until(lambda: len(received) == 1)

    assert streamer.stats["emit_errors"] == 1
    assert received[0]["rf_power_db"] == -20.0
    [(session, error, count)] = reports(caplog)
    assert session == SESSION
    assert isinstance(error, TypeError) and "float32" in str(error)
    assert count == 1


async def test_failures_are_logged_once_per_interval_with_their_number(caplog):
    sio = socketio.AsyncServer(async_mode="asgi")
    with caplog.at_level(logging.ERROR, logger="audio-streamer"):
        async with connected_client(sio), running_streamer(sio) as (streamer, playback):
            for _ in range(3):
                playback.put(message(np.float32(-20.0)))
            await until(lambda: streamer.stats["emit_errors"] == 3)
            for total in (4, 5):
                streamer._next_emit_error_report = 0.0  # The interval has passed.
                playback.put(message(np.float32(-20.0)))
                await until(lambda: streamer.stats["emit_errors"] == total)

    assert [count for _, _, count in reports(caplog)] == [1, 3, 1]


class ShuttingDown:
    """Stands in for the server while the event loop shuts down: every send is cancelled."""

    async def emit(self, *args, **kwargs):
        raise asyncio.CancelledError()


async def test_a_send_cancelled_at_shutdown_is_counted_and_not_logged(caplog):
    with caplog.at_level(logging.ERROR, logger="audio-streamer"):
        async with running_streamer(ShuttingDown()) as (streamer, playback):
            playback.put(message(-20.0))
            await until(lambda: streamer.stats["emit_errors"] == 1)

    assert reports(caplog) == []
