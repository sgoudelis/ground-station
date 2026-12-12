"""Auth state for connected sockets, shared by the socket and account handlers."""

import asyncio
import hmac
import inspect
import logging
from typing import Any, Dict, Optional, Set

logger = logging.getLogger("socket-auth")

# Auth context keyed by socket session id.
SOCKET_AUTH: Dict[str, Dict[str, Any]] = {}
# Raw session token keyed by socket session id (used for per-request revalidation).
SOCKET_TOKENS: Dict[str, str] = {}
# Setup cleanup invalidates admissions that are still awaiting authorization or DB reads.
_setup_socket_generation = 0


def get_setup_socket_generation() -> int:
    """Identify the setup-socket sweep an in-flight connection must not outlive."""
    return _setup_socket_generation

# A client sends its Socket.IO connect right after the transport opens, so a transport
# session that has joined nothing after this long is not a client that is still coming.
SOCKET_JOIN_TIMEOUT_SECONDS = 10.0
# Pending checks, kept so the tasks are not garbage-collected before they run.
_join_checks: Set["asyncio.Task[None]"] = set()


class _JoinTimeout:
    """Closes transport sessions that join no namespace within `timeout` seconds."""

    def __init__(self, sio: Any, timeout: float):
        self.sio = sio
        self.timeout = timeout
        self.socketio_connect = sio.eio.handlers["connect"]
        self.socketio_disconnect = sio.eio.handlers["disconnect"]
        # Transport sessions with a connect that a connect handler accepted. Socket.IO
        # registers the namespace before the handler decides, so that alone is no join.
        self.accepted: Set[str] = set()
        # Set once a connect handler has decided, keyed by transport session and
        # namespace. Socket.IO refuses a second connect to a namespace while one runs.
        self.deciding: Dict[tuple[str, str], asyncio.Event] = {}
        self.checked_namespaces: Set[str] = set()

    def install(self) -> None:
        # python-socketio has no hook of its own for this, so wrap its handlers.
        for namespace, handlers in self.sio.handlers.items():
            if "connect" in handlers:
                handlers["connect"] = self._note_decision(namespace, handlers["connect"])
                self.checked_namespaces.add(namespace)
        self.sio.eio.on("connect", self._on_transport_connect)
        self.sio.eio.on("disconnect", self._on_transport_disconnect)

    def _note_decision(self, namespace: str, handler: Any) -> Any:
        async def connect(sid: str, environ: Any, *args: Any) -> Any:
            eio_sid = self.sio.manager.eio_sid_from_sid(sid, namespace)
            decided = self.deciding[(eio_sid, namespace)] = asyncio.Event()
            try:
                result = handler(sid, environ, *args)
                if inspect.isawaitable(result):
                    result = await result
                # A client that left during its login has no transport left to keep.
                # Engine.IO keeps a closed session in its table until a later cleanup.
                transport = self.sio.eio.sockets.get(eio_sid)
                still_open = transport is not None and not transport.closed
                if result is not False and still_open:
                    self.accepted.add(eio_sid)
                return result
            finally:
                decided.set()
                del self.deciding[(eio_sid, namespace)]

        return connect

    async def _on_transport_connect(self, eio_sid: str, environ: Any) -> Any:
        result = await self.socketio_connect(eio_sid, environ)
        check = asyncio.create_task(self._close_if_not_joined(eio_sid))
        _join_checks.add(check)
        check.add_done_callback(_join_checks.discard)
        return result

    async def _on_transport_disconnect(self, eio_sid: str, *args: Any) -> Any:
        self.accepted.discard(eio_sid)
        return await self.socketio_disconnect(eio_sid, *args)

    def _joined(self, eio_sid: str) -> bool:
        if eio_sid in self.accepted:
            return True
        # A namespace without a connect handler has no decision to wait for.
        manager = self.sio.manager
        return any(
            manager.sid_from_eio_sid(eio_sid, namespace)
            for namespace in manager.get_namespaces()
            if namespace not in self.checked_namespaces
        )

    async def _close_if_not_joined(self, eio_sid: str) -> None:
        await asyncio.sleep(self.timeout)
        # A login still being checked can be refused after the timeout.
        while eio_sid not in self.accepted:
            pending = [event for (sid, _), event in self.deciding.items() if sid == eio_sid]
            if not pending:
                break
            await pending[0].wait()
        transport = self.sio.eio.sockets.get(eio_sid)
        if transport is None or self._joined(eio_sid):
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
            self.sio.eio.sockets.pop(eio_sid, None)
        except Exception:
            logger.debug("Failed to close transport session %s", eio_sid, exc_info=True)


def close_sessions_that_never_join(
    sio: Any, timeout: float = SOCKET_JOIN_TIMEOUT_SECONDS
) -> _JoinTimeout:
    """Close transport sessions that have not joined a namespace within `timeout` seconds.

    A transport (Engine.IO) session exists as soon as its handshake finishes, before
    any login. One whose connect was refused, or that never sent one, would otherwise
    stay open for as long as it answers pings, and the server buffers each frame sent
    on it before dropping the frame. Call this after the connect handlers are registered.
    """
    watcher = _JoinTimeout(sio, timeout)
    watcher.install()
    return watcher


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


async def disconnect_unauthenticated_sockets(sio: Any) -> list[str]:
    """Disconnect the sockets that connected without a session.

    Such sockets are only accepted while first-run setup is pending. Once setup
    completes they would stay connected and keep receiving broadcasts. That
    includes the wizard's own socket: the caller sends it the result first, and
    it connects again with a session when the user signs in.
    """
    global _setup_socket_generation
    # Advance before any await: a late setup-state result must not admit a socket
    # after this sweep has already taken its snapshot of connected clients.
    _setup_socket_generation += 1
    # Decide up front: the awaits in the helper let connects and disconnects change the maps.
    pending = sorted(set(SOCKET_AUTH) - set(SOCKET_TOKENS))
    return await _disconnect_sockets(sio, pending, "it connected before setup completed")
