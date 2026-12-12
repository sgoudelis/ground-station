# Copyright (c) 2025 Efstratios Goudelis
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
# along with this program. If not, see <https://www.gnu.org/licenses/>.
"""Sign-in throttle: the counter itself, the client address it is keyed on, and the route."""

import httpx
import pytest
import pytest_asyncio
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common import auth
from common.loginthrottle import LOGIN_ATTEMPT_LIMIT, LOGIN_ATTEMPT_WINDOW_SECONDS, LoginThrottle
from db import _create_engine
from db.models import Base
from server import startup


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _throttle(**kwargs):
    clock = _Clock()
    return LoginThrottle(limit=3, window_seconds=60, clock=clock, **kwargs), clock


def test_attempts_are_admitted_up_to_the_limit_then_refused():
    throttle, _clock = _throttle()

    admitted = [throttle.admit("203.0.113.5", "admin") for _ in range(3)]

    assert admitted == [0, 0, 0]
    assert throttle.admit("203.0.113.5", "admin") == 60


def test_other_addresses_and_usernames_are_counted_separately():
    throttle, _clock = _throttle()
    for _ in range(3):
        throttle.admit("203.0.113.5", "admin")

    assert throttle.admit("198.51.100.7", "admin") == 0
    assert throttle.admit("203.0.113.5", "operator") == 0


def test_window_slides_and_refused_attempts_do_not_extend_it():
    throttle, clock = _throttle()
    for _ in range(3):
        throttle.admit("203.0.113.5", "admin")
        clock.now += 10

    # 30 s in: the oldest attempt leaves the window in another 30 s.
    assert throttle.admit("203.0.113.5", "admin") == 30
    clock.now += 29
    assert throttle.admit("203.0.113.5", "admin") == 1
    clock.now += 1
    assert throttle.admit("203.0.113.5", "admin") == 0


def test_clear_forgets_one_client_only():
    throttle, _clock = _throttle()
    for _ in range(3):
        throttle.admit("203.0.113.5", "admin")
        throttle.admit("198.51.100.7", "admin")

    throttle.clear("203.0.113.5", "admin")

    assert throttle.admit("203.0.113.5", "admin") == 0
    assert throttle.admit("198.51.100.7", "admin") > 0


def test_tracked_entries_are_bounded():
    throttle, _clock = _throttle(max_entries=50)

    for index in range(500):
        throttle.admit("203.0.113.5", f"user{index}")

    assert len(throttle._attempts) == 50


def test_the_entry_used_least_recently_is_dropped_first():
    throttle, _clock = _throttle(max_entries=3)
    throttle.admit("203.0.113.5", "admin")
    throttle.admit("203.0.113.5", "operator")
    throttle.admit("203.0.113.5", "viewer")
    throttle.admit("203.0.113.5", "admin")
    throttle.admit("203.0.113.5", "admin")

    # A fourth entry pushes out "operator", not "admin", which was used since.
    throttle.admit("203.0.113.5", "other")

    assert throttle.admit("203.0.113.5", "admin") > 0
    assert throttle._key("203.0.113.5", "operator") not in throttle._attempts


def test_entries_stay_small_however_long_the_username():
    # The auth body limit lets a username run to about 64 KB. Stored raw, a full
    # table of them held over 600 MB; the key must not grow with the input.
    throttle, _clock = _throttle(max_entries=50)

    for index in range(50):
        throttle.admit("203.0.113.5", f"{index}" + "a" * 64 * 1024)

    assert {len(key) for key in throttle._attempts} == {32}


def test_distinct_address_and_username_pairs_never_share_an_entry():
    throttle, _clock = _throttle()
    for _ in range(3):
        throttle.admit("1", "1:2")

    # Same text when joined naively ("1" + "1:2" vs "1:1" + "2"), different pair.
    assert throttle.admit("1:1", "2") == 0


def test_a_username_with_a_lone_surrogate_is_counted():
    # JSON allows "\ud800", and plain UTF-8 encoding would raise on it.
    throttle, _clock = _throttle()
    for _ in range(3):
        assert throttle.admit("203.0.113.5", "\ud800") == 0

    assert throttle.admit("203.0.113.5", "\ud800") > 0


def test_unknown_addresses_share_one_entry_per_username():
    throttle, _clock = _throttle()
    for _ in range(3):
        throttle.admit(None, "admin")

    assert throttle.admit("", "admin") > 0


def _request(peer, forwarded_for=None):
    headers = []
    if forwarded_for is not None:
        headers.append((b"x-forwarded-for", forwarded_for.encode()))
    scope = {"type": "http", "headers": headers}
    if peer is not None:
        scope["client"] = (peer, 50000)
    return Request(scope)


@pytest.mark.parametrize(
    ("peer", "forwarded_for", "expected"),
    [
        # A direct client can put anything in the header. Only its own address counts.
        ("203.0.113.5", "198.51.100.7", "203.0.113.5"),
        ("203.0.113.5", None, "203.0.113.5"),
        # The proxy on this host is believed, and its own entry is the last one.
        ("127.0.0.1", "198.51.100.7", "198.51.100.7"),
        ("::1", "10.9.9.9, 198.51.100.7", "198.51.100.7"),
        ("127.0.0.1", None, "127.0.0.1"),
        (None, "198.51.100.7", "198.51.100.7"),
        (None, None, None),
        # An empty last entry tells nothing, so the connection's own address counts.
        ("127.0.0.1", "198.51.100.7,", "127.0.0.1"),
        # A peer that is not an IP address (a test client, a Unix socket) is not trusted.
        ("testclient", "198.51.100.7", "testclient"),
    ],
)
def test_client_address_ignores_a_forwarded_header_from_a_direct_client(
    peer, forwarded_for, expected
):
    assert startup._client_ip_from_request(_request(peer, forwarded_for)) == expected


@pytest_asyncio.fixture
async def sign_in_app(tmp_path, monkeypatch):
    """The app on a database file with one admin, as a client at a given address sees it."""
    engine = _create_engine(f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(
        auth,
        "AsyncSessionLocal",
        async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False),
    )
    await auth.bootstrap_admin("admin", "password123")

    def client(peer):
        transport = httpx.ASGITransport(app=startup.app, client=(peer, 50000))
        return httpx.AsyncClient(transport=transport, base_url="http://testserver")

    yield client
    await engine.dispose()


async def _sign_in(client, password, headers=None):
    return await client.post(
        "/api/auth/login", json={"username": "admin", "password": password}, headers=headers
    )


@pytest.mark.asyncio
async def test_sign_in_route_refuses_the_guessing_client_with_429_and_retry_after(sign_in_app):
    async with sign_in_app("203.0.113.5") as guesser, sign_in_app("198.51.100.7") as owner:
        wrong = [await _sign_in(guesser, "wrong-password") for _ in range(LOGIN_ATTEMPT_LIMIT)]
        throttled = await _sign_in(guesser, "password123")
        elsewhere = await _sign_in(owner, "password123")

    assert [reply.status_code for reply in wrong] == [401] * LOGIN_ATTEMPT_LIMIT
    assert throttled.status_code == 429
    assert throttled.json()["detail"] == auth.TOO_MANY_LOGIN_ATTEMPTS_MESSAGE
    assert 0 < int(throttled.headers["retry-after"]) <= LOGIN_ATTEMPT_WINDOW_SECONDS
    assert elsewhere.status_code == 200


@pytest.mark.asyncio
async def test_a_direct_client_cannot_dodge_the_throttle_with_a_forged_header(sign_in_app):
    async with sign_in_app("203.0.113.5") as guesser:
        replies = [
            await _sign_in(guesser, "wrong-password", {"X-Forwarded-For": f"10.0.0.{index}"})
            for index in range(LOGIN_ATTEMPT_LIMIT + 1)
        ]

    assert [reply.status_code for reply in replies] == [401] * LOGIN_ATTEMPT_LIMIT + [429]


@pytest.mark.asyncio
async def test_clients_behind_the_local_proxy_are_counted_apart(sign_in_app):
    async with sign_in_app("127.0.0.1") as proxy:
        guesses = [
            await _sign_in(proxy, "wrong-password", {"X-Forwarded-For": "203.0.113.5"})
            for _ in range(LOGIN_ATTEMPT_LIMIT + 1)
        ]
        owner = await _sign_in(proxy, "password123", {"X-Forwarded-For": "198.51.100.7"})

    assert guesses[-1].status_code == 429
    assert owner.status_code == 200
