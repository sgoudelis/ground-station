"""Auth state for connected sockets, shared by the socket and account handlers."""

import logging
from typing import Any, Dict

from common import auth as authsvc

logger = logging.getLogger("socket-auth")

# Auth context keyed by socket session id.
SOCKET_AUTH: Dict[str, Dict[str, Any]] = {}
# Raw session token keyed by socket session id (used for per-request revalidation).
SOCKET_TOKENS: Dict[str, str] = {}


async def disconnect_revoked_sockets(sio: Any) -> list[str]:
    """Disconnect sockets whose session no longer authenticates.

    A socket is otherwise revalidated only when it sends a command, so an idle
    one would keep receiving broadcasts after logout, disable or deletion.
    """
    disconnected: list[str] = []
    # Work on a copy: the awaits below let connects and disconnects change the map.
    tokens = dict(SOCKET_TOKENS)
    for sid, token in tokens.items():
        if await authsvc.authenticate_token(token, touch_last_seen=False):
            continue
        SOCKET_AUTH.pop(sid, None)
        SOCKET_TOKENS.pop(sid, None)
        logger.warning("Disconnecting socket sid=%s: its session is no longer valid", sid)
        try:
            await sio.disconnect(sid)
        except Exception:
            logger.debug("Failed to disconnect sid=%s after auth invalidation", sid, exc_info=True)
        disconnected.append(sid)
    return disconnected
