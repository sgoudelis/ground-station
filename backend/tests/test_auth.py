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

"""Unit tests for authentication helpers."""

import asyncio
import threading
import time
import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common import auth, oidc
from common.loginthrottle import LOGIN_ATTEMPT_LIMIT, LOGIN_ATTEMPT_WINDOW_SECONDS
from crud import preferences as preferencescrud
from db import _create_engine
from db.models import Base, Locations, Preferences, PreferenceScope, UserIdentities


@pytest.fixture
def patch_auth_session(db_engine, monkeypatch):
    """Bind auth module DB access to the in-memory test engine."""
    maker = async_sessionmaker(
        db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    monkeypatch.setattr(auth, "AsyncSessionLocal", maker)
    return maker


@pytest.mark.asyncio
async def test_bootstrap_admin_sets_up_first_user(patch_auth_session):
    auth._set_setup_cache(True)

    before = await auth.is_setup_required(force_refresh=True)
    assert before is True

    result = await auth.bootstrap_admin("admin", "password123")
    assert result["success"] is True
    assert result["user"]["role"] == "admin"
    assert result.get("token")

    after = await auth.is_setup_required(force_refresh=True)
    assert after is False


@pytest.mark.asyncio
async def test_bootstrap_admin_uses_initial_timezone_preference(patch_auth_session):
    result = await auth.bootstrap_admin(
        "admin", "password123", initial_preferences={"timezone": "America/New_York"}
    )
    assert result["success"] is True

    async with patch_auth_session() as session:
        timezone_row = (
            await session.execute(
                select(Preferences).where(
                    Preferences.name == "timezone",
                )
            )
        ).scalar_one()

    assert timezone_row.value == "America/New_York"


@pytest.mark.asyncio
@pytest.mark.parametrize("bootstrap_language", [None, "fr_FR"])
async def test_bootstrap_admin_saves_initial_language_and_theme_preferences(
    patch_auth_session, bootstrap_language
):
    if bootstrap_language:
        async with patch_auth_session() as session:
            session.add(
                Preferences(
                    name="language",
                    value=bootstrap_language,
                    scope=PreferenceScope.BOOTSTRAP.value,
                    user_id=None,
                )
            )
            session.add(
                Preferences(
                    name="theme", value="light", scope=PreferenceScope.BOOTSTRAP.value, user_id=None
                )
            )
            await session.commit()

    result = await auth.bootstrap_admin(
        "admin", "password123", initial_preferences={"language": "el_GR", "theme": "night"}
    )
    assert result["success"] is True

    # A new session must read the setup choice from the new user's saved preferences.
    async with patch_auth_session() as session:
        reply = await preferencescrud.fetch_user_preferences(session, result["user"]["id"])
    assert reply["success"] is True
    assert next(item["value"] for item in reply["data"] if item["name"] == "language") == "el_GR"
    assert next(item["value"] for item in reply["data"] if item["name"] == "theme") == "night"


@pytest.mark.asyncio
async def test_resolve_setup_mode_uses_admin_recovery_when_location_exists(patch_auth_session):
    async with patch_auth_session() as session:
        session.add(
            Locations(
                name="home",
                callsign="SV1ABC",
                lat=37.0,
                lon=23.0,
                alt=120,
            )
        )
        await session.commit()

    setup_mode = await auth.resolve_setup_mode(force_refresh=True)
    assert setup_mode == auth.SETUP_MODE_ADMIN_RECOVERY


@pytest.mark.asyncio
async def test_resolve_setup_mode_uses_full_setup_when_no_location_exists(patch_auth_session):
    setup_mode = await auth.resolve_setup_mode(force_refresh=True)
    assert setup_mode == auth.SETUP_MODE_FULL


@pytest.mark.asyncio
async def test_login_rejects_invalid_password(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")

    failed = await auth.login("admin", "wrong-password")
    assert failed["success"] is False

    success = await auth.login("admin", "password123")
    assert success["success"] is True
    assert success["user"]["username"] == "admin"


@pytest.mark.asyncio
async def test_login_checks_a_password_for_an_unknown_user(patch_auth_session, monkeypatch):
    await auth.bootstrap_admin("admin", "password123")
    checked = []
    verify = auth.verify_password

    def _record(password, password_hash):
        checked.append(password_hash)
        return verify(password, password_hash)

    monkeypatch.setattr(auth, "verify_password", _record)

    unknown = await auth.login("nobody", "password123")
    wrong = await auth.login("admin", "wrong-password")

    # Same reply and the same password check: neither tells the two cases apart.
    assert unknown == wrong == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}
    assert len(checked) == 2
    assert checked[0] == auth._get_decoy_password_hash()


@pytest.mark.asyncio
async def test_login_password_check_does_not_block_the_event_loop(patch_auth_session, monkeypatch):
    await auth.bootstrap_admin("admin", "password123")
    loop_thread = threading.get_ident()
    check_threads = []

    def _slow_verify(_password, _password_hash):
        check_threads.append(threading.get_ident())
        time.sleep(0.3)  # stands in for the bcrypt work
        return False

    monkeypatch.setattr(auth, "verify_password", _slow_verify)
    longest_gap = 0.0
    running = True

    async def _ticker():
        nonlocal longest_gap
        last = time.perf_counter()
        while running:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            longest_gap = max(longest_gap, now - last)
            last = now

    ticker = asyncio.create_task(_ticker())
    unknown = await auth.login("nobody", "password123")
    wrong = await auth.login("admin", "wrong-password")
    running = False
    await ticker

    assert unknown == wrong == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}
    # Both the decoy check and the real one ran elsewhere, and timers kept firing meanwhile.
    assert len(check_threads) == 2
    assert loop_thread not in check_threads
    assert longest_gap < 0.15


@pytest.mark.asyncio
async def test_login_password_checks_are_limited_to_the_worker_count(
    patch_auth_session, monkeypatch
):
    await auth.bootstrap_admin("admin", "password123")
    lock = threading.Lock()
    active = 0
    most_active = 0

    def _counting_verify(_password, _password_hash):
        nonlocal active, most_active
        with lock:
            active += 1
            most_active = max(most_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return False

    monkeypatch.setattr(auth, "verify_password", _counting_verify)

    replies = await asyncio.gather(*(auth.login(f"nobody{i}", "password123") for i in range(8)))

    assert all(reply["error"] == auth.INVALID_LOGIN_MESSAGE for reply in replies)
    # A burst of attempts runs in parallel only up to the pool size; the rest wait.
    assert most_active == auth.LOGIN_PASSWORD_CHECK_WORKERS


async def _use_up_login_attempts(username, client_ip):
    for _ in range(LOGIN_ATTEMPT_LIMIT):
        reply = await auth.login(username, "wrong-password", client_ip=client_ip)
        assert reply == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}


@pytest.mark.asyncio
async def test_login_throttles_the_guessing_client_not_the_account(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")
    await _use_up_login_attempts("admin", "203.0.113.5")

    throttled = await auth.login("admin", "password123", client_ip="203.0.113.5")
    elsewhere = await auth.login("admin", "password123", client_ip="198.51.100.7")

    # The guessing address is refused even with the right password...
    assert throttled["success"] is False
    assert throttled["throttled"] is True
    assert throttled["error"] == auth.TOO_MANY_LOGIN_ATTEMPTS_MESSAGE
    assert 0 < throttled["retry_after"] <= LOGIN_ATTEMPT_WINDOW_SECONDS
    # ...while the account's owner still signs in from another address.
    assert elsewhere["success"] is True


@pytest.mark.asyncio
async def test_login_throttle_is_the_same_for_unknown_usernames(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")
    await _use_up_login_attempts("admin", "203.0.113.5")
    await _use_up_login_attempts("nobody", "203.0.113.5")

    real = await auth.login("admin", "wrong-password", client_ip="203.0.113.5")
    unknown = await auth.login("nobody", "wrong-password", client_ip="203.0.113.5")

    # Being throttled must not tell the client which of the two names exists.
    assert real["throttled"] is True
    assert {key: unknown[key] for key in ("success", "error", "throttled")} == {
        key: real[key] for key in ("success", "error", "throttled")
    }


@pytest.mark.asyncio
async def test_throttled_login_does_no_password_work(patch_auth_session, monkeypatch):
    await auth.bootstrap_admin("admin", "password123")
    await _use_up_login_attempts("admin", "203.0.113.5")
    checks = []
    monkeypatch.setattr(auth, "verify_password", lambda *args: checks.append(args) or False)

    await auth.login("admin", "wrong-password", client_ip="203.0.113.5")

    assert checks == []


@pytest.mark.asyncio
async def test_successful_login_clears_the_attempt_count(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")
    for _ in range(3):
        for _ in range(LOGIN_ATTEMPT_LIMIT - 1):
            await auth.login("admin", "wrong-password", client_ip="203.0.113.5")
        reply = await auth.login("admin", "password123", client_ip="203.0.113.5")
        assert reply["success"] is True


@pytest.mark.asyncio
async def test_wrong_passwords_from_many_addresses_never_lock_the_account(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")
    for index in range(LOGIN_ATTEMPT_LIMIT * 2):
        await auth.login("admin", "wrong-password", client_ip=f"203.0.113.{index}")

    reply = await auth.login("admin", "password123", client_ip="198.51.100.7")

    assert reply["success"] is True
    async with patch_auth_session() as session:
        user = (await session.execute(select(auth.Users))).scalar_one()
    assert (user.failed_login_count, user.locked_until) == (0, None)


@pytest.mark.asyncio
async def test_a_lock_left_on_the_account_does_not_block_sign_in(patch_auth_session):
    # Set before this change, or by the API token dialog's own password counter.
    await auth.bootstrap_admin("admin", "password123")
    async with patch_auth_session() as session:
        user = (await session.execute(select(auth.Users))).scalar_one()
        user.failed_login_count = 3
        user.locked_until = auth._utcnow() + timedelta(minutes=10)
        await session.commit()

    reply = await auth.login("admin", "password123", client_ip="198.51.100.7")

    assert reply["success"] is True
    async with patch_auth_session() as session:
        user = (await session.execute(select(auth.Users))).scalar_one()
    assert (user.failed_login_count, user.locked_until) == (0, None)


@pytest.mark.asyncio
async def test_attempts_refused_as_busy_do_not_count_toward_the_throttle(
    patch_auth_session, monkeypatch
):
    await auth.bootstrap_admin("admin", "password123")
    monkeypatch.setattr(auth, "LOGIN_PASSWORD_CHECK_LIMIT", 1)
    release = threading.Event()
    verify = auth.verify_password

    def _held_verify(password, password_hash):
        release.wait(5)
        return verify(password, password_hash)

    monkeypatch.setattr(auth, "verify_password", _held_verify)
    holding = asyncio.create_task(auth.login("nobody", "password123", client_ip="192.0.2.1"))
    await asyncio.sleep(0.05)  # the one slot is now taken
    busy = [
        await auth.login("admin", "wrong-password", client_ip="203.0.113.5")
        for _ in range(LOGIN_ATTEMPT_LIMIT)
    ]
    release.set()
    await holding

    assert all(reply.get("busy") for reply in busy)
    # None of those used up an attempt, so the client still has all of them.
    await _use_up_login_attempts("admin", "203.0.113.5")


@pytest.mark.asyncio
async def test_parallel_login_attempts_cannot_exceed_the_limit(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")

    replies = await asyncio.gather(
        *(
            auth.login("admin", "wrong-password", client_ip="203.0.113.5")
            for _ in range(LOGIN_ATTEMPT_LIMIT * 3)
        )
    )

    checked = [reply for reply in replies if not reply.get("throttled")]
    assert len(checked) == LOGIN_ATTEMPT_LIMIT


@pytest.mark.asyncio
async def test_login_reports_a_disabled_account_only_with_the_right_password(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")
    created = await auth.create_user("operator1", "password456", "operator")
    await auth.update_user(created["data"]["id"], is_active=False)

    wrong = await auth.login("operator1", "wrong-password")
    right = await auth.login("operator1", "password456")

    assert wrong == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}
    assert right == {"success": False, "error": "User is disabled."}


def _change_account_during_password_check(monkeypatch, change):
    """Run `change` after the password was checked but before sign-in decides."""
    real_check = auth._check_login_password_off_loop

    async def check_then_change(password, password_hash):
        matches = await real_check(password, password_hash)
        await change()
        return matches

    monkeypatch.setattr(auth, "_check_login_password_off_loop", check_then_change)
    return real_check


@pytest.mark.asyncio
async def test_password_reset_during_sign_in_invalidates_the_old_password(
    patch_auth_session, monkeypatch
):
    await auth.bootstrap_admin("admin", "password123")
    created = await auth.create_user("operator1", "password456", "operator")
    user_id = created["data"]["id"]

    async def reset():
        reply = await auth.reset_user_password(user_id, "new-password789")
        assert reply["success"] is True

    real_check = _change_account_during_password_check(monkeypatch, reset)
    in_progress = await auth.login("operator1", "password456")
    monkeypatch.setattr(auth, "_check_login_password_off_loop", real_check)
    old_password = await auth.login("operator1", "password456")
    new_password = await auth.login("operator1", "new-password789")

    # The old password matched the hash read before the reset; it must not sign in.
    assert in_progress == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}
    assert old_password == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}
    assert new_password["success"] is True


@pytest.mark.asyncio
async def test_account_disabled_or_deleted_during_sign_in_is_refused(
    patch_auth_session, monkeypatch
):
    await auth.bootstrap_admin("admin", "password123")
    disabled = await auth.create_user("operator1", "password456", "operator")
    deleted = await auth.create_user("operator2", "password456", "operator")

    async def disable():
        await auth.update_user(disabled["data"]["id"], is_active=False)

    async def delete():
        await auth.delete_user(deleted["data"]["id"])

    real_check = _change_account_during_password_check(monkeypatch, disable)
    disabled_reply = await auth.login("operator1", "password456")
    monkeypatch.setattr(auth, "_check_login_password_off_loop", real_check)
    _change_account_during_password_check(monkeypatch, delete)
    deleted_reply = await auth.login("operator2", "password456")

    assert disabled_reply == {"success": False, "error": "User is disabled."}
    assert deleted_reply == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}


@pytest.mark.asyncio
async def test_last_admin_cannot_be_deactivated(patch_auth_session):
    first_admin = await auth.bootstrap_admin("admin", "password123")
    admin_user_id = first_admin["user"]["id"]

    update_reply = await auth.update_user(admin_user_id, is_active=False)
    assert update_reply["success"] is False
    assert "active admin" in update_reply["error"].lower()


@pytest.mark.asyncio
async def test_bootstrap_admin_claims_bootstrap_preferences(patch_auth_session):
    async with patch_auth_session() as session:
        session.add(
            Preferences(
                name="theme",
                value="light",
                scope=PreferenceScope.BOOTSTRAP.value,
                user_id=None,
            )
        )
        await session.commit()

    bootstrap_reply = await auth.bootstrap_admin("admin", "password123")
    assert bootstrap_reply["success"] is True
    created_user_id = bootstrap_reply["user"]["id"]

    async with patch_auth_session() as session:
        user_rows = (
            (
                await session.execute(
                    select(Preferences).where(Preferences.scope == PreferenceScope.USER.value)
                )
            )
            .scalars()
            .all()
        )
        bootstrap_rows = (
            (
                await session.execute(
                    select(Preferences).where(Preferences.scope == PreferenceScope.BOOTSTRAP.value)
                )
            )
            .scalars()
            .all()
        )

    theme_row = next((row for row in user_rows if row.name == "theme"), None)
    assert theme_row is not None
    assert theme_row.value == "light"
    assert str(theme_row.user_id) == created_user_id
    assert len(bootstrap_rows) == 0


def test_operator_cannot_run_admin_only_commands():
    assert auth.is_command_allowed_for_role("get-locations", "operator") is True
    assert auth.is_command_allowed_for_role("update-preferences", "operator") is True
    assert auth.is_command_allowed_for_role("update-system-preferences", "operator") is False
    assert auth.is_command_allowed_for_role("update-app-config", "operator") is False
    assert auth.is_command_allowed_for_role("test-oidc-connection", "operator") is False
    assert auth.is_command_allowed_for_role("test-oidc-connection", "admin") is True
    assert auth.is_command_allowed_for_role("probe-sdr", "operator") is False
    assert auth.is_command_allowed_for_role("probe-sdr", "admin") is True
    assert auth.is_command_allowed_for_role("query-soapy-server", "operator") is False
    assert auth.is_command_allowed_for_role("query-soapy-server", "admin") is True
    assert auth.is_command_allowed_for_role("database-backup.full_backup", "operator") is False


def test_setup_mode_only_allows_setup_scoped_commands():
    assert auth.is_command_allowed_during_setup("get-locations") is True
    assert auth.is_command_allowed_during_setup("setup.finalize") is True
    assert auth.is_command_allowed_during_setup("setup.status") is True

    assert auth.is_command_allowed_during_setup("background-task.start") is False
    assert auth.is_command_allowed_during_setup("background-task.list") is False
    assert auth.is_command_allowed_during_setup("sync-satellite-data") is False
    assert auth.is_command_allowed_during_setup("database-backup.full_restore") is False
    assert auth.is_command_allowed_during_setup("setup.restore") is False


def test_extract_session_cookie_token_from_cookie_header():
    cookie_header = f"foo=bar; {auth.AUTH_SESSION_COOKIE_NAME}=session-token-123; theme=dark"
    assert auth.extract_session_cookie_token(cookie_header) == "session-token-123"


def test_extract_session_cookie_token_returns_none_when_missing():
    assert auth.extract_session_cookie_token("foo=bar; theme=dark") is None


def test_extract_cookie_token_normalizes_blank_values():
    assert auth.extract_cookie_token("   ") is None


@pytest_asyncio.fixture
async def file_auth_db(tmp_path, monkeypatch):
    """Auth on a database file, where every session has its own connection as in the app.

    The in-memory test engine shares one connection, which hides what concurrent
    sign-ins and resets do to each other.
    """
    engine = _create_engine(f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(
        auth,
        "AsyncSessionLocal",
        async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False),
    )
    auth._set_setup_cache(True)
    yield engine
    await engine.dispose()


@pytest.mark.asyncio
async def test_login_holds_no_database_connection_during_the_password_check(
    file_auth_db, monkeypatch
):
    await auth.bootstrap_admin("admin", "password123")
    verify = auth.verify_password
    release = threading.Event()

    def _held_verify(password, password_hash):
        release.wait(5)
        return verify(password, password_hash)

    monkeypatch.setattr(auth, "verify_password", _held_verify)

    attempts = [asyncio.create_task(auth.login("admin", "password123"))]
    attempts += [asyncio.create_task(auth.login(f"nobody{i}", "password123")) for i in range(6)]
    await asyncio.sleep(0.2)  # two are being checked and five wait for a worker
    connections_in_use = file_auth_db.sync_engine.pool.checkedout()
    release.set()
    replies = await asyncio.gather(*attempts)

    # Neither the sign-ins being checked nor the ones waiting their turn hold a connection.
    assert connections_in_use == 0
    assert replies[0]["success"] is True
    assert all(reply["error"] == auth.INVALID_LOGIN_MESSAGE for reply in replies[1:])


@pytest.mark.asyncio
async def test_login_refuses_new_attempts_when_too_many_are_waiting(
    patch_auth_session, monkeypatch
):
    await auth.bootstrap_admin("admin", "password123")
    monkeypatch.setattr(auth, "LOGIN_PASSWORD_CHECK_LIMIT", 4)
    release = threading.Event()
    checks = []

    def _held_verify(_password, _password_hash):
        checks.append(1)
        release.wait(5)
        return False

    monkeypatch.setattr(auth, "verify_password", _held_verify)

    attempts = [asyncio.create_task(auth.login(f"nobody{i}", "password123")) for i in range(4)]
    await asyncio.sleep(0.05)  # all four are now waiting for, or in, a password check
    # The limit applies to any username, known or not, and before any lookup.
    refused_known = await auth.login("admin", "password123")
    refused_unknown = await auth.login("nobody", "password123")
    release.set()
    replies = await asyncio.gather(*attempts)
    monkeypatch.setattr(auth, "verify_password", lambda _password, _hash: True)
    afterwards = await auth.login("admin", "password123")

    busy = {"success": False, "error": auth.LOGIN_BUSY_MESSAGE, "busy": True}
    assert refused_known == refused_unknown == busy
    assert all(reply["error"] == auth.INVALID_LOGIN_MESSAGE for reply in replies)
    # The refused attempts cost no password check, and the slots are free again.
    assert len(checks) == 4
    assert afterwards["success"] is True


@pytest.mark.asyncio
async def test_password_reset_between_the_final_check_and_the_session_revokes_it(
    file_auth_db, monkeypatch
):
    await auth.bootstrap_admin("admin", "password123")
    created = await auth.create_user("operator1", "password456", "operator")
    user_id = created["data"]["id"]
    create_session = auth._create_session
    resets = []

    async def reset_then_create_session(*args, **kwargs):
        # Sign-in has made its last check of the account and is about to add the
        # session. Start a reset now and give it time to do all it can.
        resets.append(asyncio.create_task(auth.reset_user_password(user_id, "new-password789")))
        await asyncio.sleep(0.3)
        return await create_session(*args, **kwargs)

    monkeypatch.setattr(auth, "_create_session", reset_then_create_session)
    in_progress = await auth.login("operator1", "password456")
    reset_reply = await resets[0]
    monkeypatch.setattr(auth, "_create_session", create_session)

    assert reset_reply["success"] is True
    # Whichever of the two finished first, the old password holds no session afterwards.
    if in_progress["success"]:
        assert await auth.authenticate_token(in_progress["token"]) is None
    old_password = await auth.login("operator1", "password456")
    new_password = await auth.login("operator1", "new-password789")
    assert old_password == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}
    assert new_password["success"] is True


def _provider_identity():
    return oidc.OidcIdentity(
        issuer="https://idp.example",
        subject="sub-1",
        groups=[],
        preferred_username="jane",
        email=None,
    )


def _run_during(monkeypatch, step, change):
    """Start `change` at `step`, after the checks, and give it time to do all it can."""
    original = getattr(auth, step)
    started = []

    async def change_then_step(*args, **kwargs):
        if not started:
            started.append(asyncio.create_task(change()))
            await asyncio.sleep(0.3)
        return await original(*args, **kwargs)

    monkeypatch.setattr(auth, step, change_then_step)
    return started


async def _session_id(token):
    return (await auth.authenticate_token(token))["session_id"]


@pytest.mark.asyncio
async def test_password_reset_while_a_link_is_saved_leaves_no_link(file_auth_db, monkeypatch):
    await auth.bootstrap_admin("admin", "password123")
    user_id = (await auth.create_user("operator1", "password456", "operator"))["data"]["id"]
    session_id = await _session_id((await auth.login("operator1", "password456"))["token"])

    resets = _run_during(
        monkeypatch,
        "_drop_leftover_identity",
        lambda: auth.reset_user_password(user_id, "new-password789"),
    )
    await auth.oidc_link_identity(user_id, session_id, _provider_identity())

    assert (await resets[0])["success"] is True
    # Whichever finished first, someone who knew the old password keeps no way in.
    assert (await auth.get_sign_in_methods(user_id))["has_identity"] is False


@pytest.mark.asyncio
async def test_unlink_during_a_provider_sign_in_ends_it(file_auth_db, monkeypatch):
    await auth.bootstrap_admin("admin", "password123")
    user_id = (await auth.create_user("operator1", "password456", "operator"))["data"]["id"]
    session_id = await _session_id((await auth.login("operator1", "password456"))["token"])
    linked = await auth.oidc_link_identity(user_id, session_id, _provider_identity())
    assert linked["success"] is True

    unlinks = _run_during(
        monkeypatch, "_create_session", lambda: auth.unlink_user_identity(user_id)
    )
    reply = await auth.oidc_sign_in(_provider_identity(), "operator")

    assert (await unlinks[0])["success"] is True
    if reply["success"]:
        assert await auth.authenticate_token(reply["token"]) is None


@pytest.mark.asyncio
async def test_password_reset_during_a_provider_confirmation_ends_it(file_auth_db, monkeypatch):
    await auth.bootstrap_admin("admin", "password123")
    signed_in = await auth.oidc_sign_in(_provider_identity(), "operator")
    user_id = signed_in["user"]["id"]
    session_id = await _session_id(signed_in["token"])

    resets = _run_during(
        monkeypatch,
        "_create_session",
        lambda: auth.reset_user_password(user_id, "new-password789"),
    )
    reply = await auth.oidc_reauthenticate(user_id, session_id, _provider_identity(), "operator")

    assert (await resets[0])["success"] is True
    if reply["success"]:
        assert await auth.authenticate_token(reply["token"]) is None


async def _add_identity(maker, user_id, issuer="https://idp.example", subject="sub-1"):
    async with maker() as session:
        session.add(UserIdentities(user_id=uuid.UUID(user_id), issuer=issuer, subject=subject))
        await session.commit()


@pytest.mark.asyncio
async def test_delete_user_removes_identity_rows(patch_auth_session):
    admin = await auth.bootstrap_admin("admin", "password123")
    created = await auth.create_user("operator1", "password123", "operator")
    assert created["success"] is True
    await _add_identity(patch_auth_session, created["data"]["id"])

    reply = await auth.delete_user(created["data"]["id"], actor_user_id=admin["user"]["id"])
    assert reply["success"] is True

    # Foreign keys are off in SQLite, so only the explicit delete keeps this table clean.
    async with patch_auth_session() as session:
        remaining = (await session.execute(select(UserIdentities))).scalars().all()
    assert remaining == []


@pytest.mark.asyncio
async def test_identity_is_unique_per_issuer_and_subject(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")
    first = await auth.create_user("operator1", "password123", "operator")
    second = await auth.create_user("operator2", "password123", "operator")
    await _add_identity(patch_auth_session, first["data"]["id"])

    # The same provider account cannot point at a second local user.
    with pytest.raises(IntegrityError):
        await _add_identity(patch_auth_session, second["data"]["id"])


@pytest.mark.asyncio
async def test_user_has_at_most_one_identity_per_issuer(patch_auth_session):
    await auth.bootstrap_admin("admin", "password123")
    created = await auth.create_user("operator1", "password123", "operator")
    await _add_identity(patch_auth_session, created["data"]["id"], subject="sub-1")

    with pytest.raises(IntegrityError):
        await _add_identity(patch_auth_session, created["data"]["id"], subject="sub-2")

    # A different provider is allowed.
    await _add_identity(
        patch_auth_session, created["data"]["id"], issuer="https://other.example", subject="sub-1"
    )
