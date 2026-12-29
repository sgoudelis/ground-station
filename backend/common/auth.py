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

"""Authentication and authorization helpers."""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import logging
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from typing import Any, Dict, Optional

from passlib.context import CryptContext
from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError

from common import oidc
from common.loginthrottle import login_throttle
from common.oidc import OidcIdentity
from common.timezones import station_timezone
from db import AsyncSessionLocal
from db.models import (
    ApiTokens,
    AuthSessions,
    Locations,
    Preferences,
    PreferenceScope,
    UserIdentities,
    UserRole,
    Users,
)

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
_username_regex = re.compile(r"^[a-zA-Z0-9._-]{3,64}$")

_session_ttl_default_days = 15
_session_ttl_keep_active_days = 365
INVALID_LOGIN_MESSAGE = "Invalid username or password."
TOO_MANY_LOGIN_ATTEMPTS_MESSAGE = "Too many sign-in attempts. Try again later."
_setup_cache_ttl_seconds = 3.0
_setup_cache: Dict[str, Any] = {"value": True, "expires_at": 0.0}
_sqlite_lock_retry_delays_seconds = (0.25, 0.5, 1.0, 2.0)
AUTH_SESSION_COOKIE_NAME = "gs_session"
# Socket.IO room used for authenticated-only broadcasts.
AUTHENTICATED_SOCKET_ROOM = "authenticated"
SETUP_MODE_NONE = "none"
SETUP_MODE_FULL = "full_setup"
SETUP_MODE_ADMIN_RECOVERY = "admin_recovery"
logger = logging.getLogger(__name__)

setup_allowed_commands = {
    "get-locations",
    "get-location-timezone",
    # Setup mode exposes only setup-scoped commands until the first admin exists.
    "setup.finalize",
    "setup.status",
}

# Commands that can significantly alter global system state are admin-only.
admin_only_commands = {
    "calendar.external.update",
    "update-app-config",
    "test-oidc-connection",
    "update-system-preferences",
    "sync-satellite-data",
    "background-task.start",
    "background-task.stop",
    "service.restart_service",
    "submit-camera",
    "edit-camera",
    "delete-camera",
    "submit-location",
    "edit-location",
    "delete-location",
    "submit-rig",
    "edit-rig",
    "delete-rig",
    "submit-rotator",
    "edit-rotator",
    "delete-rotator",
    "submit-sdr",
    "edit-sdr",
    "probe-sdr",
    "query-soapy-server",
    "delete-sdr",
    "get-orbital-sources",
    "submit-orbital-sources",
    "edit-orbital-source",
    "delete-orbital-sources",
    "get-tle-sources",
    "submit-tle-sources",
    "edit-tle-source",
    "delete-tle-sources",
    "submit-satellite",
    "edit-satellite",
    "delete-satellite",
    "submit-satellite-group",
    "edit-satellite-group",
    "delete-satellite-group",
    "submit-transmitter",
    "edit-transmitter",
    "delete-transmitter",
}

admin_only_prefixes = (
    "usage.",
    "database-backup.",
    "transmitter-import.",
    "users.",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalize_username(username: str) -> str:
    return str(username or "").strip().lower()


def _normalize_role(role: str | None) -> str:
    value = str(role or "").strip().lower()
    admin_role = str(UserRole.ADMIN.value)
    operator_role = str(UserRole.OPERATOR.value)
    if value == admin_role:
        return admin_role
    if value == operator_role:
        return operator_role
    raise ValueError("Invalid role. Expected 'admin' or 'operator'.")


def _validate_username(username: str) -> str:
    normalized = _normalize_username(username)
    if not _username_regex.match(normalized):
        raise ValueError(
            "Username must be 3-64 chars and use only letters, numbers, '.', '_' or '-'."
        )
    return normalized


def _validate_password(password: str) -> str:
    value = str(password or "")
    if len(value) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    return value


def _serialize_user(user: Users) -> Dict[str, Any]:
    return {
        "id": str(user.id),
        "username": user.username,
        "role": user.role,
        "is_active": bool(user.is_active),
        # Accounts created through a sign-in provider have no password to type.
        "has_password": has_usable_password(user.password_hash),
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "updated_at": user.updated_at.isoformat() if user.updated_at else None,
    }


def _to_uuid(value: Optional[str]) -> Optional[uuid.UUID]:
    if value is None:
        return None
    return uuid.UUID(str(value))


def hash_password(password: str) -> str:
    return str(_pwd_context.hash(password))


# Accounts created through a sign-in provider have no password. Their password_hash holds
# this prefix plus random text: the column stays NOT NULL, and no bcrypt hash starts with it.
_unusable_password_prefix = "!"


def make_unusable_password() -> str:
    return _unusable_password_prefix + secrets.token_urlsafe(32)


def has_usable_password(password_hash: Any) -> bool:
    return bool(password_hash) and not str(password_hash).startswith(_unusable_password_prefix)


def verify_password(password: str, password_hash: str) -> bool:
    # passlib raises on a value it cannot identify, so refuse unusable markers first.
    if not has_usable_password(password_hash):
        return False
    return bool(_pwd_context.verify(password, password_hash))


_decoy_password_hash: Optional[str] = None
_decoy_password_hash_lock = threading.Lock()


def _get_decoy_password_hash() -> str:
    """Hash checked when a sign-in names no user, so that it takes as long as a real one."""
    global _decoy_password_hash
    # Sign-in checks run in worker threads; the lock keeps the first two from both hashing.
    with _decoy_password_hash_lock:
        if _decoy_password_hash is None:
            # Hashed once on first use; nobody knows the password, so it never matches.
            _decoy_password_hash = hash_password(secrets.token_urlsafe(32))
        return _decoy_password_hash


# One bcrypt check is a few hundred milliseconds of CPU. Sign-in checks run in their own
# small thread pool: the event loop stays free, and a burst of attempts queues here instead
# of taking every core or the shared default executor.
LOGIN_PASSWORD_CHECK_WORKERS = 2
_login_password_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=LOGIN_PASSWORD_CHECK_WORKERS, thread_name_prefix="login-password"
)


# Sign-ins that may be waiting for, or running, a password check at once. Past this a
# sign-in is refused straight away: with two workers the last one in still waits about
# two seconds, and a flood cannot build an ever longer queue.
LOGIN_PASSWORD_CHECK_LIMIT = 16
LOGIN_BUSY_MESSAGE = "Too many sign-in attempts. Try again in a moment."
_pending_login_checks = 0


def _check_login_password(password: str, password_hash: Optional[str]) -> bool:
    """Blocking sign-in check; with no stored hash it checks the decoy instead."""
    if password_hash is None:
        password_hash = _get_decoy_password_hash()
    elif not has_usable_password(password_hash):
        # An account with no password must take as long to refuse as any other.
        verify_password(password, _get_decoy_password_hash())
        return False
    return verify_password(password, password_hash)


async def _check_login_password_off_loop(password: str, password_hash: Optional[str]) -> bool:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _login_password_executor, _check_login_password, password, password_hash
    )


def extract_socket_token(auth_payload: Any) -> Optional[str]:
    if isinstance(auth_payload, dict):
        token = auth_payload.get("token")
    elif isinstance(auth_payload, str):
        token = auth_payload
    else:
        token = None

    if token is None:
        return None
    value = str(token).strip()
    return value or None


def coerce_keep_session_active(value: Any) -> bool:
    """Normalize login payload values into a strict boolean flag."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off", ""}:
            return False
    return False


def extract_bearer_token(authorization_header: Optional[str]) -> Optional[str]:
    if not authorization_header:
        return None

    parts = authorization_header.strip().split(" ", 1)
    if len(parts) != 2:
        return None

    scheme, token = parts
    if scheme.lower() != "bearer":
        return None

    value = token.strip()
    return value or None


def extract_cookie_token(cookie_value: Any) -> Optional[str]:
    if cookie_value is None:
        return None

    value = str(cookie_value).strip()
    return value or None


def extract_session_cookie_token(cookie_header: Optional[str]) -> Optional[str]:
    """Extract the auth session token from a raw Cookie header."""
    if not cookie_header:
        return None

    jar = SimpleCookie()
    try:
        jar.load(str(cookie_header))
    except Exception:
        return None

    morsel = jar.get(AUTH_SESSION_COOKIE_NAME)
    if morsel is None:
        return None

    return extract_cookie_token(morsel.value)


def is_admin_role(role: Optional[str]) -> bool:
    admin_role = str(UserRole.ADMIN.value)
    return str(role or "").strip().lower() == admin_role


def is_command_allowed_for_role(command: str, role: str) -> bool:
    normalized_command = str(command or "").strip()
    normalized_role = str(role or "").strip().lower()

    if normalized_role == UserRole.ADMIN.value:
        return True

    if normalized_role != UserRole.OPERATOR.value:
        return False

    if normalized_command in admin_only_commands:
        return False

    if any(normalized_command.startswith(prefix) for prefix in admin_only_prefixes):
        return False

    return True


def is_command_allowed_during_setup(command: str) -> bool:
    return str(command or "").strip() in setup_allowed_commands


async def is_setup_required(force_refresh: bool = False) -> bool:
    now_ts = time.monotonic()
    if not force_refresh and now_ts < float(_setup_cache["expires_at"]):
        return bool(_setup_cache["value"])

    async with AsyncSessionLocal() as session:
        count_result = await session.execute(select(func.count()).select_from(Users))
        users_count = int(count_result.scalar_one() or 0)

    setup_required = users_count == 0
    _setup_cache["value"] = setup_required
    _setup_cache["expires_at"] = now_ts + _setup_cache_ttl_seconds
    return setup_required


async def resolve_setup_mode(force_refresh: bool = False) -> str:
    """
    Classify setup UX surface when there are zero users.

    Existing deployments that lost users should not be forced through full first-time setup.
    We currently use persisted location presence as the migration-safe signal.
    """
    setup_required = await is_setup_required(force_refresh=force_refresh)
    if not setup_required:
        return SETUP_MODE_NONE

    try:
        async with AsyncSessionLocal() as session:
            existing_location_id = (
                await session.execute(select(Locations.id).limit(1))
            ).scalar_one_or_none()
            if existing_location_id is not None:
                return SETUP_MODE_ADMIN_RECOVERY
    except Exception:
        # Fall back to the full setup flow whenever detection cannot be evaluated.
        pass

    return SETUP_MODE_FULL


def _set_setup_cache(value: bool) -> None:
    _setup_cache["value"] = bool(value)
    _setup_cache["expires_at"] = time.monotonic() + _setup_cache_ttl_seconds


def _is_sqlite_locked_error(exc: OperationalError) -> bool:
    message = str(getattr(exc, "orig", exc) or "").strip().lower()
    return "database is locked" in message or "database table is locked" in message


async def _retry_after_sqlite_lock(
    exc: OperationalError,
    *,
    operation_name: str,
    attempt_index: int,
) -> bool:
    if not _is_sqlite_locked_error(exc):
        return False
    if attempt_index >= len(_sqlite_lock_retry_delays_seconds):
        return False

    delay_seconds = _sqlite_lock_retry_delays_seconds[attempt_index]
    logger.warning(
        "SQLite lock during %s, retrying in %.2fs (attempt %s/%s)",
        operation_name,
        delay_seconds,
        attempt_index + 1,
        len(_sqlite_lock_retry_delays_seconds) + 1,
    )
    await asyncio.sleep(delay_seconds)
    return True


def _resolve_session_ttl_days(keep_session_active: bool) -> int:
    return _session_ttl_keep_active_days if keep_session_active else _session_ttl_default_days


async def _create_session(
    session: Any,
    user_id: uuid.UUID,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
    session_ttl_days: Optional[int] = None,
    reauthenticated_at: Optional[datetime] = None,
) -> tuple[str, AuthSessions]:
    now = _utcnow()
    ttl_days = max(int(session_ttl_days or _session_ttl_default_days), 1)
    raw_token = secrets.token_urlsafe(48)
    session_row = AuthSessions(
        user_id=user_id,
        token_hash=_hash_token(raw_token),
        expires_at=now + timedelta(days=ttl_days),
        last_seen_at=now,
        created_ip=client_ip,
        created_user_agent=user_agent,
        reauthenticated_at=reauthenticated_at,
        created_at=now,
        updated_at=now,
    )
    session.add(session_row)
    await session.flush()
    return raw_token, session_row


async def bootstrap_admin(
    username: str,
    password: str,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
    initial_preferences: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    normalized_username = _validate_username(username)
    validated_password = _validate_password(password)
    now = _utcnow()
    max_attempts = len(_sqlite_lock_retry_delays_seconds) + 1

    for attempt_index in range(max_attempts):
        async with AsyncSessionLocal() as session:
            try:
                # BEGIN IMMEDIATE serializes bootstrap writes on SQLite so setup can only complete once.
                await session.execute(text("BEGIN IMMEDIATE"))
                count_result = await session.execute(select(func.count()).select_from(Users))
                users_count = int(count_result.scalar_one() or 0)
                if users_count > 0:
                    await session.rollback()
                    _set_setup_cache(False)
                    return {"success": False, "error": "Setup already completed."}

                user_row = Users(
                    username=normalized_username,
                    username_norm=normalized_username,
                    password_hash=hash_password(validated_password),
                    role=UserRole.ADMIN.value,
                    is_active=True,
                    created_at=now,
                    updated_at=now,
                )
                session.add(user_row)
                await session.flush()

                # Claim legacy bootstrap-scoped user preferences for this first admin.
                # This keeps pre-auth preference values after setup without runtime fallbacks.
                from crud import preferences as preferencescrud

                claim_reply = await preferencescrud.claim_bootstrap_preferences(
                    session, user_row.id, initial_preferences=initial_preferences
                )
                if not claim_reply.get("success"):
                    await session.rollback()
                    return {
                        "success": False,
                        "error": str(
                            claim_reply.get("error") or "Failed to claim bootstrap preferences."
                        ),
                    }

                token, _ = await _create_session(
                    session,
                    user_row.id,
                    client_ip=client_ip,
                    user_agent=user_agent,
                )

                await session.commit()
                _set_setup_cache(False)
                return {"success": True, "token": token, "user": _serialize_user(user_row)}
            except IntegrityError:
                await session.rollback()
                return {"success": False, "error": "Username already exists."}
            except ValueError as exc:
                await session.rollback()
                return {"success": False, "error": str(exc)}
            except OperationalError as exc:
                await session.rollback()
                should_retry = await _retry_after_sqlite_lock(
                    exc,
                    operation_name="bootstrap_admin",
                    attempt_index=attempt_index,
                )
                if should_retry:
                    continue
                raise
            except Exception:
                await session.rollback()
                raise

    raise RuntimeError("bootstrap_admin retry loop exhausted unexpectedly")


async def _run_with_sqlite_lock_retry(operation_name: str, operation: Any) -> Any:
    """Run `operation(session)` in its own session, again if SQLite reports a lock."""
    max_attempts = len(_sqlite_lock_retry_delays_seconds) + 1
    for attempt_index in range(max_attempts):
        async with AsyncSessionLocal() as session:
            try:
                return await operation(session)
            except OperationalError as exc:
                await session.rollback()
                locked = exc
        # The session is closed here, so no connection is held during the wait.
        if not await _retry_after_sqlite_lock(
            locked, operation_name=operation_name, attempt_index=attempt_index
        ):
            raise locked

    raise RuntimeError(f"{operation_name} retry loop exhausted unexpectedly")


async def login(
    username: str,
    password: str,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
    keep_session_active: bool = False,
) -> Dict[str, Any]:
    global _pending_login_checks

    if await is_setup_required():
        return {"success": False, "error": "Setup is required before login."}

    normalized_username = _normalize_username(username)
    if not normalized_username or not password:
        return {"success": False, "error": INVALID_LOGIN_MESSAGE}

    # Refused before the user is looked up, so the reply says nothing about the username.
    if _pending_login_checks >= LOGIN_PASSWORD_CHECK_LIMIT:
        return {"success": False, "error": LOGIN_BUSY_MESSAGE, "busy": True}

    # Throttled per client address and username, whether or not the user exists.
    # An account is never locked: a client that keeps guessing slows down only
    # itself, and the same reply for unknown usernames reveals nothing. Counted
    # after the check above, so an attempt refused as busy does not use one up.
    retry_after = login_throttle.admit(client_ip, normalized_username)
    if retry_after:
        return {
            "success": False,
            "error": TOO_MANY_LOGIN_ATTEMPTS_MESSAGE,
            "throttled": True,
            "retry_after": retry_after,
        }

    stmt = select(Users).where(Users.username_norm == normalized_username).limit(1)

    async def read_account(session: Any) -> Optional[tuple[uuid.UUID, str]]:
        user_row = (await session.execute(stmt)).scalar_one_or_none()
        return (user_row.id, user_row.password_hash) if user_row is not None else None

    _pending_login_checks += 1
    try:
        checked = await _run_with_sqlite_lock_retry("login", read_account)
        # Check the password before anything is reported, and check one even when the
        # user does not exist. Otherwise the reply, or how long it takes, tells an
        # anonymous client which usernames are real. No database connection is held
        # while the check waits for a worker and runs.
        checked_hash = checked[1] if checked is not None else None
        password_matches = await _check_login_password_off_loop(password, checked_hash)
    finally:
        _pending_login_checks -= 1

    async def decide(session: Any) -> Dict[str, Any]:
        now = _utcnow()
        if password_matches and checked is not None:
            # The account may have changed while the password was checked, and may
            # still change now. This update applies only if the account is the one
            # that was checked: same password hash and active. It takes the write
            # lock, and the session row is added in the same transaction, so a
            # password reset either lands first and stops the sign-in here, or lands
            # after it and revokes the new session with the others.
            claimed = await session.execute(
                update(Users)
                .where(
                    and_(
                        Users.id == checked[0],
                        Users.password_hash == checked_hash,
                        Users.is_active.is_(True),
                    )
                )
                .values(failed_login_count=0, locked_until=None, last_login_at=now, updated_at=now)
                .execution_options(synchronize_session=False)
            )
            if claimed.rowcount == 1:
                token, _ = await _create_session(
                    session,
                    checked[0],
                    client_ip=client_ip,
                    user_agent=user_agent,
                    # Keep-auth checkbox extends token TTL to one year; otherwise 15 days.
                    session_ttl_days=_resolve_session_ttl_days(keep_session_active),
                )
                user_row = (
                    await session.execute(select(Users).where(Users.id == checked[0]))
                ).scalar_one()
                await session.commit()
                return {"success": True, "token": token, "user": _serialize_user(user_row)}
            await session.rollback()

        # Not signed in. Read the account as it is now to choose the reply.
        user_row = (await session.execute(stmt)).scalar_one_or_none()
        if user_row is None:
            return {"success": False, "error": INVALID_LOGIN_MESSAGE}

        # A password that matched a hash the account no longer has does not count.
        still_matches = (
            password_matches
            and checked is not None
            and user_row.id == checked[0]
            and user_row.password_hash == checked_hash
        )

        if still_matches and not user_row.is_active:
            # Only someone who knows the password learns the account is disabled.
            return {"success": False, "error": "User is disabled."}

        return {"success": False, "error": INVALID_LOGIN_MESSAGE}

    result: Dict[str, Any] = await _run_with_sqlite_lock_retry("login", decide)
    if result.get("success"):
        login_throttle.clear(client_ip, normalized_username)
    return result


async def authenticate_token(
    token: Optional[str], touch_last_seen: bool = True
) -> Optional[Dict[str, Any]]:
    if not token:
        return None

    token_hash = _hash_token(token)
    now = _utcnow()

    async with AsyncSessionLocal() as session:
        stmt = (
            select(AuthSessions, Users)
            .join(Users, Users.id == AuthSessions.user_id)
            .where(
                and_(
                    AuthSessions.token_hash == token_hash,
                    AuthSessions.revoked_at.is_(None),
                    AuthSessions.expires_at > now,
                    Users.is_active.is_(True),
                )
            )
            .limit(1)
        )
        row = (await session.execute(stmt)).first()
        if row is None:
            return None

        auth_session: AuthSessions = row[0]
        user_row: Users = row[1]

        if touch_last_seen:
            auth_session.last_seen_at = now
            auth_session.updated_at = now
            try:
                await session.commit()
            except OperationalError as exc:
                await session.rollback()
                if not _is_sqlite_locked_error(exc):
                    raise
                # Last-seen updates are best-effort and should not break valid auth checks.

        return {
            "session_id": str(auth_session.id),
            "user_id": str(user_row.id),
            "username": user_row.username,
            "role": user_row.role,
            "is_active": bool(user_row.is_active),
        }


async def logout(token: Optional[str], reason: str = "logout") -> None:
    if not token:
        return

    token_hash = _hash_token(token)
    now = _utcnow()
    max_attempts = len(_sqlite_lock_retry_delays_seconds) + 1

    for attempt_index in range(max_attempts):
        async with AsyncSessionLocal() as session:
            try:
                await session.execute(
                    update(AuthSessions)
                    .where(
                        and_(
                            AuthSessions.token_hash == token_hash, AuthSessions.revoked_at.is_(None)
                        )
                    )
                    .values(
                        revoked_at=now,
                        revoke_reason=reason,
                        updated_at=now,
                    )
                )
                await session.commit()
                return
            except OperationalError as exc:
                await session.rollback()
                should_retry = await _retry_after_sqlite_lock(
                    exc,
                    operation_name="logout",
                    attempt_index=attempt_index,
                )
                if should_retry:
                    continue
                raise

    raise RuntimeError("logout retry loop exhausted unexpectedly")


async def trim_inactive_auth_sessions(keep_last: int = 300) -> Dict[str, Any]:
    """
    Keep a bounded history of inactive auth sessions.

    Inactive sessions are revoked or expired rows. Active sessions are never deleted.
    """
    keep_count = max(int(keep_last), 0)
    now = _utcnow()

    async with AsyncSessionLocal() as session:
        # Select stale/inactive sessions ordered newest -> oldest, then keep only the newest N.
        # Anything after that offset is safe to delete without impacting active logins.
        stale_ids_stmt = (
            select(AuthSessions.id)
            .where(or_(AuthSessions.revoked_at.isnot(None), AuthSessions.expires_at <= now))
            .order_by(AuthSessions.updated_at.desc(), AuthSessions.created_at.desc())
            .offset(keep_count)
        )
        stale_ids = list((await session.execute(stale_ids_stmt)).scalars().all())
        if not stale_ids:
            return {"success": True, "deleted": 0, "kept": keep_count}

        await session.execute(delete(AuthSessions).where(AuthSessions.id.in_(stale_ids)))
        await session.commit()
        return {"success": True, "deleted": len(stale_ids), "kept": keep_count}


async def list_users() -> Dict[str, Any]:
    async with AsyncSessionLocal() as session:
        rows = (
            (await session.execute(select(Users).order_by(Users.created_at.asc()))).scalars().all()
        )
        linked_ids = set((await session.execute(select(UserIdentities.user_id))).scalars().all())
        data = []
        for row in rows:
            item = _serialize_user(row)
            # Lets admins see which accounts can sign in through the provider.
            item["has_identity"] = row.id in linked_ids
            data.append(item)
        return {"success": True, "data": data}


async def create_user(
    username: str,
    password: str,
    role: str,
    actor_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    normalized_username = _validate_username(username)
    validated_password = _validate_password(password)
    normalized_role = _normalize_role(role)
    now = _utcnow()
    actor_id = _to_uuid(actor_user_id) if actor_user_id else None

    async with AsyncSessionLocal() as session:
        try:
            existing = (
                await session.execute(
                    select(Users).where(Users.username_norm == normalized_username).limit(1)
                )
            ).scalar_one_or_none()
            if existing:
                return {"success": False, "error": "Username already exists."}

            user_row = Users(
                username=normalized_username,
                username_norm=normalized_username,
                password_hash=hash_password(validated_password),
                role=normalized_role,
                is_active=True,
                created_by_user_id=actor_id,
                updated_by_user_id=actor_id,
                created_at=now,
                updated_at=now,
            )
            session.add(user_row)
            await session.flush()
            # Save the station default once; later location edits must not change
            # an account's personal timezone preference.
            session.add(
                Preferences(
                    user_id=user_row.id,
                    scope=PreferenceScope.USER.value,
                    name="timezone",
                    value=await station_timezone(session),
                    added=now,
                    updated=now,
                )
            )
            await session.commit()
            await session.refresh(user_row)
            return {"success": True, "data": _serialize_user(user_row)}
        except IntegrityError:
            await session.rollback()
            return {"success": False, "error": "Username already exists."}


async def update_user(
    user_id: str,
    role: Optional[str] = None,
    is_active: Optional[bool] = None,
    actor_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    target_id = _to_uuid(user_id)
    actor_id = _to_uuid(actor_user_id) if actor_user_id else None
    now = _utcnow()

    async with AsyncSessionLocal() as session:
        user_row = (
            await session.execute(select(Users).where(Users.id == target_id).limit(1))
        ).scalar_one_or_none()
        if user_row is None:
            return {"success": False, "error": "User not found."}

        next_role = user_row.role if role is None else _normalize_role(role)
        next_active = bool(user_row.is_active if is_active is None else is_active)

        # Keep at least one active admin at all times.
        is_target_active_admin = user_row.role == UserRole.ADMIN.value and bool(user_row.is_active)
        is_demoting_or_deactivating_admin = is_target_active_admin and (
            next_role != UserRole.ADMIN.value or not next_active
        )
        if is_demoting_or_deactivating_admin:
            admin_count = (
                await session.execute(
                    select(func.count())
                    .select_from(Users)
                    .where(
                        and_(
                            Users.role == UserRole.ADMIN.value,
                            Users.is_active.is_(True),
                            Users.id != user_row.id,
                        )
                    )
                )
            ).scalar_one()
            if int(admin_count or 0) == 0:
                return {"success": False, "error": "At least one active admin is required."}

        user_row.role = next_role
        user_row.is_active = next_active
        user_row.updated_by_user_id = actor_id
        user_row.updated_at = now
        await session.commit()
        await session.refresh(user_row)
        return {"success": True, "data": _serialize_user(user_row)}


async def reset_user_password(
    user_id: str,
    new_password: str,
    actor_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    target_id = _to_uuid(user_id)
    validated_password = _validate_password(new_password)
    actor_id = _to_uuid(actor_user_id) if actor_user_id else None
    now = _utcnow()

    async with AsyncSessionLocal() as session:
        user_row = (
            await session.execute(select(Users).where(Users.id == target_id).limit(1))
        ).scalar_one_or_none()
        if user_row is None:
            return {"success": False, "error": "User not found."}

        # Replacing a password shuts out whoever knew the old one, and that person could
        # have linked their own provider account with it, so the links go too. An account
        # without a password was created by its provider sign-in: giving it a first
        # password must not take that sign-in away.
        if has_usable_password(user_row.password_hash):
            await session.execute(
                delete(UserIdentities).where(UserIdentities.user_id == user_row.id)
            )
        has_identity = await _has_identity(session, user_row.id)

        user_row.password_hash = hash_password(validated_password)
        user_row.failed_login_count = 0
        user_row.locked_until = None
        user_row.updated_by_user_id = actor_id
        user_row.updated_at = now

        await session.execute(
            update(AuthSessions)
            .where(and_(AuthSessions.user_id == user_row.id, AuthSessions.revoked_at.is_(None)))
            .values(
                revoked_at=now,
                revoke_reason="password_reset",
                updated_at=now,
            )
        )
        await session.execute(
            update(ApiTokens)
            .where(and_(ApiTokens.user_id == user_row.id, ApiTokens.revoked_at.is_(None)))
            .values(revoked_at=now, updated_at=now)
        )
        await session.commit()
        await session.refresh(user_row)
        return {
            "success": True,
            "data": {**_serialize_user(user_row), "has_identity": has_identity},
        }


async def unlink_user_identity(
    user_id: str,
    actor_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Remove an account's provider link and sign the account out (admin action)."""
    target_id = _to_uuid(user_id)
    actor_id = _to_uuid(actor_user_id) if actor_user_id else None
    now = _utcnow()

    async with AsyncSessionLocal() as session:
        user_row = (
            await session.execute(select(Users).where(Users.id == target_id).limit(1))
        ).scalar_one_or_none()
        if user_row is None:
            return {"success": False, "error": "User not found."}
        if not await _has_identity(session, user_row.id):
            return {"success": False, "error": "No provider account is linked."}
        if not has_usable_password(user_row.password_hash):
            # The link is the only way into this account.
            return {
                "success": False,
                "error": "Set a password for this account before removing its provider link.",
            }

        await session.execute(delete(UserIdentities).where(UserIdentities.user_id == user_row.id))
        user_row.updated_by_user_id = actor_id
        user_row.updated_at = now
        # Sessions do not record how they were started, so end all of them.
        await session.execute(
            update(AuthSessions)
            .where(and_(AuthSessions.user_id == user_row.id, AuthSessions.revoked_at.is_(None)))
            .values(revoked_at=now, revoke_reason="identity_unlinked", updated_at=now)
        )
        await session.commit()
        await session.refresh(user_row)
        return {"success": True, "data": {**_serialize_user(user_row), "has_identity": False}}


async def delete_user(
    user_id: str,
    actor_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    target_id = _to_uuid(user_id)
    actor_id = _to_uuid(actor_user_id) if actor_user_id else None

    if actor_id and target_id == actor_id:
        return {"success": False, "error": "You cannot delete your own account."}

    async with AsyncSessionLocal() as session:
        user_row = (
            await session.execute(select(Users).where(Users.id == target_id).limit(1))
        ).scalar_one_or_none()
        if user_row is None:
            return {"success": False, "error": "User not found."}

        if user_row.role == UserRole.ADMIN.value and bool(user_row.is_active):
            admin_count = (
                await session.execute(
                    select(func.count())
                    .select_from(Users)
                    .where(
                        and_(
                            Users.role == UserRole.ADMIN.value,
                            Users.is_active.is_(True),
                            Users.id != user_row.id,
                        )
                    )
                )
            ).scalar_one()
            if int(admin_count or 0) == 0:
                return {"success": False, "error": "At least one active admin is required."}

        # SQLite foreign keys are off, so ON DELETE CASCADE does not fire: remove the
        # provider links here, or the orphan row would keep that provider account from
        # ever signing in again (issuer + subject is unique).
        await session.execute(delete(UserIdentities).where(UserIdentities.user_id == user_row.id))
        await session.execute(delete(Users).where(Users.id == user_row.id))
        await session.commit()
        return {"success": True, "data": {"id": str(user_row.id), "username": user_row.username}}


# --- Sign-in through an OpenID Connect provider -----------------------------------------
#
# `common.oidc` validates the provider's answer; the functions below turn a validated
# identity into an account and a session. Identities are matched only by issuer + subject.

# Provider sign-ins get a short session, so someone removed at the provider loses access
# within a day. Password sessions keep their own lifetime.
OIDC_SESSION_TTL_DAYS = 1

# Error codes the browser may see, in addition to those in common.oidc.
OIDC_ERROR_SETUP_REQUIRED = "setup_required"
OIDC_ERROR_USER_DISABLED = "user_disabled"
OIDC_ERROR_USERNAME_TAKEN = "username_taken"
OIDC_ERROR_IDENTITY_IN_USE = "identity_in_use"
OIDC_ERROR_ALREADY_LINKED = "already_linked"
OIDC_ERROR_IDENTITY_MISMATCH = "identity_mismatch"
OIDC_ERROR_SESSION_REQUIRED = "session_required"
OIDC_ERROR_PASSWORD_REQUIRED = "password_required"
OIDC_ERROR_PASSWORD_INCORRECT = "password_incorrect"
OIDC_ERROR_ACCOUNT_LOCKED = "account_locked"

_username_disallowed_chars = re.compile(r"[^a-z0-9._-]")


async def _has_identity(session: Any, user_id: Any) -> bool:
    identity_id = (
        await session.execute(
            select(UserIdentities.id).where(UserIdentities.user_id == user_id).limit(1)
        )
    ).scalar_one_or_none()
    return identity_id is not None


async def get_sign_in_methods(user_id: Optional[str]) -> Dict[str, bool]:
    """How a user can sign in, for the account screens."""
    target_id = _to_uuid(user_id) if user_id else None
    if target_id is None:
        return {"has_password": False, "has_identity": False}
    async with AsyncSessionLocal() as session:
        password_hash = (
            await session.execute(select(Users.password_hash).where(Users.id == target_id))
        ).scalar_one_or_none()
        has_identity = await _has_identity(session, target_id)
    return {
        "has_password": has_usable_password(password_hash),
        "has_identity": has_identity,
    }


def _oidc_error(code: str) -> Dict[str, Any]:
    return {"success": False, "error_code": code}


def derive_oidc_username(
    preferred_username: Optional[str], email: Optional[str], subject: str
) -> str:
    """Pick a local username for a new provider account.

    Tries `preferred_username`, then the local part of `email`, reduced to the characters
    local usernames allow. Falls back to a stable name built from the subject.
    """
    for candidate in (preferred_username, email):
        value = str(candidate or "").strip().lower()
        if "@" in value:
            value = value.split("@", 1)[0]
        value = _username_disallowed_chars.sub("", value)[:64]
        if _username_regex.match(value):
            return value
    digest = hashlib.sha256(subject.encode("utf-8")).hexdigest()[:12]
    return f"user-{digest}"


async def _find_identity(session: Any, issuer: str, subject: str) -> Optional[tuple[Any, Any]]:
    # Joined to Users so a leftover identity row can never resolve to a session.
    row = (
        await session.execute(
            select(UserIdentities, Users)
            .join(Users, Users.id == UserIdentities.user_id)
            .where(and_(UserIdentities.issuer == issuer, UserIdentities.subject == subject))
            .limit(1)
        )
    ).first()
    return (row[0], row[1]) if row else None


async def _drop_leftover_identity(session: Any, issuer: str, subject: str) -> None:
    """Remove an identity row whose user no longer exists.

    Foreign keys are off at runtime, so a row can outlive its user (for example after a
    single-table restore of `users`). Left in place, its unique constraint would refuse
    that provider account for good. Only call this after _find_identity found nothing.
    """
    await session.execute(
        delete(UserIdentities).where(
            and_(
                UserIdentities.issuer == issuer,
                UserIdentities.subject == subject,
                UserIdentities.user_id.not_in(select(Users.id)),
            )
        )
    )


async def _find_identity_for_user(session: Any, user_id: Any, issuer: str) -> Any:
    return (
        await session.execute(
            select(UserIdentities)
            .where(and_(UserIdentities.user_id == user_id, UserIdentities.issuer == issuer))
            .limit(1)
        )
    ).scalar_one_or_none()


def _new_identity(
    user_id: Any, issuer: str, subject: str, now: datetime, signed_in: bool
) -> UserIdentities:
    return UserIdentities(
        user_id=user_id,
        issuer=issuer,
        subject=subject,
        last_login_at=now if signed_in else None,
        created_at=now,
        updated_at=now,
    )


async def _is_last_active_admin(session: Any, user_row: Any) -> bool:
    if user_row.role != UserRole.ADMIN.value or not user_row.is_active:
        return False
    other_admins = (
        await session.execute(
            select(func.count())
            .select_from(Users)
            .where(
                and_(
                    Users.role == UserRole.ADMIN.value,
                    Users.is_active.is_(True),
                    Users.id != user_row.id,
                )
            )
        )
    ).scalar_one()
    return int(other_admins or 0) == 0


async def _apply_provider_role(session: Any, user_row: Any, role: str) -> None:
    """Give an account the role its provider groups map to.

    The provider decides the role every time it confirms someone, except that the last
    active admin is never demoted (same rule as update_user).
    """
    if user_row.role == role:
        return
    if await _is_last_active_admin(session, user_row):
        logger.warning("Not demoting user %s: they are the last active admin", user_row.id)
        return
    user_row.role = role


async def _run_identity_change(operation_name: str, work: Any) -> Dict[str, Any]:
    """Run `work(session)` holding the write lock from its first check to its commit.

    Without the lock, a password reset, disable or unlink could land between the two, and
    the link or session added afterwards would survive it.
    """

    async def locked_work(session: Any) -> Dict[str, Any]:
        await session.execute(text("BEGIN IMMEDIATE"))
        reply: Dict[str, Any] = await work(session)
        return reply

    result: Dict[str, Any] = await _run_with_sqlite_lock_retry(operation_name, locked_work)
    return result


async def oidc_sign_in(
    identity: OidcIdentity,
    role: Optional[str],
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> Dict[str, Any]:
    """Sign in with a validated provider identity, creating the account on first use.

    `role` comes from the provider's groups (`oidc.resolve_role`); None means the person
    is in neither mapped group and is refused.
    """
    if await is_setup_required():
        return _oidc_error(OIDC_ERROR_SETUP_REQUIRED)
    if role is None:
        return _oidc_error(oidc.ERROR_NO_ROLE)
    normalized_role = _normalize_role(role)

    async def attempt(session: Any) -> Dict[str, Any]:
        now = _utcnow()
        found = await _find_identity(session, identity.issuer, identity.subject)

        user_row: Any
        identity_row: Any
        if found is not None:
            identity_row, user_row = found
            if not user_row.is_active:
                return _oidc_error(OIDC_ERROR_USER_DISABLED)
            await _apply_provider_role(session, user_row, normalized_role)
            identity_row.last_login_at = now
            identity_row.updated_at = now
        else:
            # Not linked: a row left behind by a removed user must not block this person.
            await _drop_leftover_identity(session, identity.issuer, identity.subject)
            username = derive_oidc_username(
                identity.preferred_username, identity.email, identity.subject
            )
            taken = (
                await session.execute(
                    select(Users.id).where(Users.username_norm == username).limit(1)
                )
            ).scalar_one_or_none()
            if taken is not None:
                # Never attach to an account by name: that person must sign in with the
                # password and link the provider account themselves.
                return _oidc_error(OIDC_ERROR_USERNAME_TAKEN)

            user_row = Users(
                username=username,
                username_norm=username,
                password_hash=make_unusable_password(),
                role=normalized_role,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            session.add(user_row)
            await session.flush()
            # Same personal timezone default that create_user() saves.
            session.add(
                Preferences(
                    user_id=user_row.id,
                    scope=PreferenceScope.USER.value,
                    name="timezone",
                    value=await station_timezone(session),
                    added=now,
                    updated=now,
                )
            )
            session.add(_new_identity(user_row.id, identity.issuer, identity.subject, now, True))

        user_row.last_login_at = now
        user_row.updated_at = now
        token, _ = await _create_session(
            session,
            user_row.id,
            client_ip=client_ip,
            user_agent=user_agent,
            session_ttl_days=OIDC_SESSION_TTL_DAYS,
        )
        await session.commit()
        return {"success": True, "token": token, "user": _serialize_user(user_row)}

    async def work(session: Any) -> Dict[str, Any]:
        try:
            return await attempt(session)
        except IntegrityError:
            # Another sign-in created the same username or identity at the same moment.
            # The flushes raise this before the commit, so the whole attempt is covered.
            await session.rollback()
            return _oidc_error(OIDC_ERROR_USERNAME_TAKEN)

    return await _run_identity_change("oidc_sign_in", work)


async def _is_live_session(session: Any, user_id: Any, session_id: Any, now: datetime) -> bool:
    """True while the session that started a link or reauth is still signed in."""
    if session_id is None:
        return False
    row = (
        await session.execute(
            select(AuthSessions.id).where(
                and_(
                    AuthSessions.id == session_id,
                    AuthSessions.user_id == user_id,
                    AuthSessions.revoked_at.is_(None),
                    AuthSessions.expires_at > now,
                )
            )
        )
    ).scalar_one_or_none()
    return row is not None


async def oidc_confirm_link_password(user_id: Optional[str], password: str) -> Optional[str]:
    """Check the current password before a link starts; returns an error code or None.

    Linking adds a way to sign in that outlives a password change, so a browser session
    alone is not enough to start it (same rule as creating an API token).
    """
    target_id = _to_uuid(user_id) if user_id else None
    if target_id is None:
        return OIDC_ERROR_SESSION_REQUIRED

    async with AsyncSessionLocal() as session:
        now = _utcnow()
        user_row = (
            await session.execute(select(Users).where(Users.id == target_id).limit(1))
        ).scalar_one_or_none()
        if user_row is None:
            return OIDC_ERROR_SESSION_REQUIRED
        if not user_row.is_active:
            return OIDC_ERROR_USER_DISABLED
        if not has_usable_password(user_row.password_hash):
            # Nothing to confirm with: an admin sets a password for the account first.
            return OIDC_ERROR_PASSWORD_REQUIRED
        if user_row.locked_until and user_row.locked_until > now:
            return OIDC_ERROR_ACCOUNT_LOCKED
        if not await _check_login_password_off_loop(password, user_row.password_hash):
            # Same counter and limits as creating an API token, so a stolen browser
            # session cannot be used to make unlimited password guesses here.
            user_row.failed_login_count = int(user_row.failed_login_count or 0) + 1
            if user_row.failed_login_count >= 5:
                user_row.failed_login_count = 0
                user_row.locked_until = now + timedelta(minutes=10)
            await session.commit()
            return OIDC_ERROR_PASSWORD_INCORRECT
        if user_row.failed_login_count or user_row.locked_until:
            user_row.failed_login_count = 0
            user_row.locked_until = None
            await session.commit()
    return None


async def oidc_link_identity(
    user_id: Optional[str], session_id: Optional[str], identity: OidcIdentity
) -> Dict[str, Any]:
    """Attach a provider identity to an existing, signed-in account.

    `session_id` is the session that started the link; it must still be signed in.
    The role is not changed and no session is created.
    """
    if not user_id or not session_id:
        return _oidc_error(OIDC_ERROR_SESSION_REQUIRED)
    target_id = _to_uuid(user_id)
    start_session_id = _to_uuid(session_id)

    async def work(session: Any) -> Dict[str, Any]:
        now = _utcnow()
        user_row = (
            await session.execute(select(Users).where(Users.id == target_id).limit(1))
        ).scalar_one_or_none()
        # A logout or revoke during the provider round trip cancels the link.
        if user_row is None or not await _is_live_session(
            session, target_id, start_session_id, now
        ):
            return _oidc_error(OIDC_ERROR_SESSION_REQUIRED)
        if not user_row.is_active:
            return _oidc_error(OIDC_ERROR_USER_DISABLED)

        found = await _find_identity(session, identity.issuer, identity.subject)
        if found is not None:
            if found[1].id == user_row.id:
                # Already linked to this same account: nothing to do.
                return {"success": True, "user": _serialize_user(user_row)}
            return _oidc_error(OIDC_ERROR_IDENTITY_IN_USE)
        if await _find_identity_for_user(session, user_row.id, identity.issuer) is not None:
            return _oidc_error(OIDC_ERROR_ALREADY_LINKED)
        # A row left behind by a removed user must not block the link.
        await _drop_leftover_identity(session, identity.issuer, identity.subject)

        session.add(_new_identity(user_row.id, identity.issuer, identity.subject, now, False))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return _oidc_error(OIDC_ERROR_IDENTITY_IN_USE)
        return {"success": True, "user": _serialize_user(user_row)}

    return await _run_identity_change("oidc_link_identity", work)


async def oidc_reauthenticate(
    user_id: Optional[str],
    session_id: Optional[str],
    identity: OidcIdentity,
    role: Optional[str],
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> Dict[str, Any]:
    """Confirm a signed-in user through the provider and swap in a fresh session.

    Used where a password account would retype its password (creating API tokens).
    `role` comes from the provider's groups, as in oidc_sign_in: the fresh session must
    not outlive access the provider has taken away, so None is refused here too.
    """
    if not user_id or not session_id:
        return _oidc_error(OIDC_ERROR_SESSION_REQUIRED)
    if role is None:
        return _oidc_error(oidc.ERROR_NO_ROLE)
    normalized_role = _normalize_role(role)
    target_id = _to_uuid(user_id)
    old_session_id = _to_uuid(session_id)

    async def work(session: Any) -> Dict[str, Any]:
        now = _utcnow()
        # Never revive a session that was logged out or revoked meanwhile.
        if not await _is_live_session(session, target_id, old_session_id, now):
            return _oidc_error(OIDC_ERROR_SESSION_REQUIRED)
        found = await _find_identity(session, identity.issuer, identity.subject)
        if found is None or found[1].id != target_id:
            return _oidc_error(OIDC_ERROR_IDENTITY_MISMATCH)
        identity_row: Any = found[0]
        user_row: Any = found[1]
        if not user_row.is_active:
            return _oidc_error(OIDC_ERROR_USER_DISABLED)

        await _apply_provider_role(session, user_row, normalized_role)
        identity_row.last_login_at = now
        identity_row.updated_at = now
        token, _ = await _create_session(
            session,
            user_row.id,
            client_ip=client_ip,
            user_agent=user_agent,
            session_ttl_days=OIDC_SESSION_TTL_DAYS,
            # The only place that sets this: the person just proved who they are.
            reauthenticated_at=now,
        )
        await session.execute(
            update(AuthSessions)
            .where(
                and_(
                    AuthSessions.id == old_session_id,
                    AuthSessions.user_id == user_row.id,
                    AuthSessions.revoked_at.is_(None),
                )
            )
            .values(revoked_at=now, revoke_reason="reauth", updated_at=now)
        )
        await session.commit()
        return {"success": True, "token": token, "user": _serialize_user(user_row)}

    return await _run_identity_change("oidc_reauthenticate", work)
