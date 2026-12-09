"""Auth state for connected sockets, shared by the socket and account handlers."""

import asyncio
import hmac
import logging
from typing import Any, Dict, Optional, Set

logger = logging.getLogger("socket-auth")

# Auth context keyed by socket session id.
SOCKET_AUTH: Dict[str, Dict[str, Any]] = {}
# Raw session token keyed by socket session id (used for per-request revalidation).
SOCKET_TOKENS: Dict[str, str] = {}

# A client sends its Socket.IO connect right after the transport opens, so a transport
# session that has joined nothing after this long is not a client that is still coming.
SOCKET_JOIN_TIMEOUT_SECONDS = 10.0
# Pending checks, kept so the tasks are not garbage-collected before they run.
_join_checks: Set["asyncio.Task[None]"] = set()


def close_sessions_that_never_join(sio: Any, timeout: float = SOCKET_JOIN_TIMEOUT_SECONDS) -> None:
    """Close transport sessions that have not joined a namespace within `timeout` seconds.

    A transport (Engine.IO) session exists as soon as its handshake finishes, before
    any login. One whose connect was refused, or that never sent one, would otherwise
    stay open for as long as it answers pings, and the server buffers each frame sent
    on it before dropping the frame.
    """
    # python-socketio has no hook of its own for this, so wrap its transport handler.
    socketio_connect = sio.eio.handlers["connect"]

    async def close_if_not_joined(eio_sid: str) -> None:
        await asyncio.sleep(timeout)
        joined = any(
            sio.manager.sid_from_eio_sid(eio_sid, namespace)
            for namespace in sio.manager.get_namespaces()
        )
        transport = sio.eio.sockets.get(eio_sid)
        if joined or transport is None:
            # Joined, or the client has already gone.
            return
        logger.warning("Closing transport session %s: it joined no namespace", eio_sid)
        try:
            # Not sio.eio.disconnect(): it waits for the client to read the close
            # packet, which a polling client that has stopped asking never does.
            await transport.close(wait=False)
            # The close packet only asks the client to go. The end marker makes the
            # WebSocket writer close the connection now, not at the ping timeout.
            await transport.queue.put(None)
            sio.eio.sockets.pop(eio_sid, None)
        except Exception:
            logger.debug("Failed to close transport session %s", eio_sid, exc_info=True)

    async def on_transport_connect(eio_sid: str, environ: Any) -> Any:
        result = await socketio_connect(eio_sid, environ)
        check = asyncio.create_task(close_if_not_joined(eio_sid))
        _join_checks.add(check)
        check.add_done_callback(_join_checks.discard)
        return result

    sio.eio.on("connect", on_transport_connect)


async def _disconnect_sockets(sio: Any, sids: list[str], reason: str) -> list[str]:
    for sid in sids:
        SOCKET_AUTH.pop(sid, None)
        SOCKET_TOKENS.pop(sid, None)
        logger.warning("Disconnecting socket sid=%s: %s", sid, reason)
        try:
            await sio.disconnect(sid)
        except Exception:
            # One socket that will not close must not keep the others open.
            logger.debug("Failed to disconnect sid=%s after auth invalidation", sid, exc_info=True)
    return sids


async def disconnect_session_sockets(sio: Any, token: Optional[str]) -> list[str]:
    """Disconnect the sockets that were opened with one session token.

    A socket is otherwise revalidated only when it sends a command, so an idle
    one would keep receiving broadcasts after its session is revoked.
    """
    if not token:
        return []
    # Matched in memory only: closing these sockets must not depend on reading
    # any session, least of all an unrelated one, from the database.
    sids = [
        sid
        for sid, held in SOCKET_TOKENS.items()
        if hmac.compare_digest(held.encode(), token.encode())
    ]
    return await _disconnect_sockets(sio, sids, "its session was revoked")


async def disconnect_user_sockets(sio: Any, user_id: Optional[str]) -> list[str]:
    """Disconnect every socket of one user, whichever session or token opened it."""
    target = str(user_id or "").strip()
    if not target:
        return []
    sids = [
        sid for sid, context in SOCKET_AUTH.items() if str(context.get("user_id") or "") == target
    ]
    return await _disconnect_sockets(sio, sids, "its user was disabled, reset or deleted")
