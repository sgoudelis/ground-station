# Copyright (c) 2026 Efstratios Goudelis
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Sign-in attempt throttle, kept in memory.

Attempts are counted per client address and username. A client that keeps
guessing slows down only itself, and the account stays usable from everywhere
else.
"""

import hashlib
import math
import threading
import time
from collections import OrderedDict, deque
from typing import Callable, Deque, Optional

LOGIN_ATTEMPT_LIMIT = 5
LOGIN_ATTEMPT_WINDOW_SECONDS = 10 * 60
# Bounds memory when a client invents usernames. Filling it takes far longer
# than one window, so a client cannot push out its own entry to start afresh.
LOGIN_THROTTLE_MAX_ENTRIES = 10_000

# Fixed-size digest of (address, username). Neither is length-checked before
# it gets here, so storing them raw would let a client fill the table with
# entries of up to the auth body limit (64 KB) each.
_Key = bytes


class LoginThrottle:
    """Sliding-window limit on sign-in attempts for one address and username."""

    def __init__(
        self,
        limit: int = LOGIN_ATTEMPT_LIMIT,
        window_seconds: float = LOGIN_ATTEMPT_WINDOW_SECONDS,
        max_entries: int = LOGIN_THROTTLE_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self.max_entries = max_entries
        self._clock = clock
        self._attempts: "OrderedDict[_Key, Deque[float]]" = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _key(client_ip: Optional[str], username: str) -> _Key:
        # Clients whose address is unknown share one entry per username.
        address = str(client_ip or "unknown")
        # The length prefix keeps distinct pairs from hashing the same text.
        # surrogatepass: a JSON body can carry lone surrogates, which plain
        # UTF-8 encoding would reject.
        material = f"{len(address)}:{address}\0{username}"
        return hashlib.sha256(material.encode("utf-8", "surrogatepass")).digest()

    def admit(self, client_ip: Optional[str], username: str) -> int:
        """Count one attempt. Returns 0 when it may proceed, else seconds to wait."""
        key = self._key(client_ip, username)
        with self._lock:
            now = self._clock()
            attempts = self._attempts.get(key)
            if attempts is None:
                attempts = deque()
                self._attempts[key] = attempts
                # The entry used least recently goes first.
                while len(self._attempts) > self.max_entries:
                    self._attempts.popitem(last=False)
            while attempts and now - attempts[0] >= self.window_seconds:
                attempts.popleft()
            if len(attempts) >= self.limit:
                # Not counted: a refused attempt must not extend the wait. Attempts
                # that left the window are gone, so the wait is always above zero.
                return math.ceil(self.window_seconds - (now - attempts[0]))
            # Counted before the password is checked, so attempts sent in
            # parallel cannot all slip under the limit.
            attempts.append(now)
            self._attempts.move_to_end(key)
            return 0

    def clear(self, client_ip: Optional[str], username: str) -> None:
        """Forget the attempts of a client that has just signed in."""
        with self._lock:
            self._attempts.pop(self._key(client_ip, username), None)

    def reset(self) -> None:
        with self._lock:
            self._attempts.clear()


login_throttle = LoginThrottle()
