"""Auth state for connected sockets, shared by the socket and account handlers."""

import hmac
import logging
from typing import Any, Dict, Optional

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
