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
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""Tests for turning a validated provider identity into an account and a session."""

import secrets
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common import apitokens, auth, oidc
from db.models import AuthSessions, Preferences, UserIdentities, Users
from handlers.entities import apitokens as token_handlers
from handlers.routing import dispatcher

pytestmark = pytest.mark.unit

ISSUER = "https://idp.example/application/o/gs/"
# Made up on each run for the test admin; the link tests have to type it again.
ADMIN_PASSWORD = secrets.token_urlsafe(12)


@pytest.fixture
def maker(db_engine, monkeypatch):
    """Bind auth module DB access to the in-memory test engine."""
    session_maker = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(auth, "AsyncSessionLocal", session_maker)
    auth._set_setup_cache(True)
    return session_maker


@pytest.fixture
async def admin(maker):
    result = await auth.bootstrap_admin("admin", ADMIN_PASSWORD)
    assert result["success"] is True
    await auth.is_setup_required(force_refresh=True)
    return result


def _identity(subject="sub-1", preferred_username="jane", email="jane@example.org"):
    return oidc.OidcIdentity(
        issuer=ISSUER,
        subject=subject,
        groups=[],
        preferred_username=preferred_username,
        email=email,
    )


async def _user(maker, username):
    async with maker() as session:
        return (
            await session.execute(select(Users).where(Users.username_norm == username))
        ).scalar_one_or_none()


async def _identities(maker):
    async with maker() as session:
        return (await session.execute(select(UserIdentities))).scalars().all()


async def _sid(maker, token):
    """Session id of a signed-in token, as the start route records it."""
    return str((await _session_for(maker, token)).id)


async def _login_sid(maker, username, password):
    result = await auth.login(username, password)
    assert result["success"] is True
    return await _sid(maker, result["token"])


async def _session_for(maker, token):
    async with maker() as session:
        return (
            await session.execute(
                select(AuthSessions).where(AuthSessions.token_hash == auth._hash_token(token))
            )
        ).scalar_one()


# --- Unusable passwords ---------------------------------------------------------------


def test_unusable_password_never_verifies():
    marker = auth.make_unusable_password()
    assert marker.startswith("!")
    assert auth.has_usable_password(marker) is False
    assert auth.has_usable_password(auth.hash_password("password123")) is True
    # passlib would raise on these; verify_password must just say no.
    assert auth.verify_password("anything", marker) is False
    assert auth.verify_password("anything", "") is False


async def test_password_sign_in_to_a_no_password_account_checks_the_decoy(
    maker, admin, monkeypatch
):
    created = await auth.oidc_sign_in(_identity(), "operator")
    assert created["success"] is True
    checked = []
    verify = auth.verify_password

    def _record(password, password_hash):
        checked.append(password_hash)
        return verify(password, password_hash)

    monkeypatch.setattr(auth, "verify_password", _record)

    reply = await auth.login("jane", "password123")

    # Refused like a wrong password, after the same amount of hashing as one.
    assert reply == {"success": False, "error": auth.INVALID_LOGIN_MESSAGE}
    assert checked == [auth._get_decoy_password_hash()]


# --- Usernames ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("preferred", "email", "expected"),
    [
        ("Jane", None, "jane"),
        ("jane.doe@corp.example", None, "jane.doe"),
        ("Jane Doe", None, "janedoe"),
        ("jo", "joanna@example.org", "joanna"),
        (None, "Bob_Smith@example.org", "bob_smith"),
        ("x" * 80, None, "x" * 64),
    ],
)
def test_derive_username(preferred, email, expected):
    assert auth.derive_oidc_username(preferred, email, "sub-1") == expected


def test_derive_username_falls_back_to_subject():
    first = auth.derive_oidc_username("ж", "", "sub-1")
    assert first.startswith("user-")
    assert first == auth.derive_oidc_username(None, None, "sub-1")
    assert first != auth.derive_oidc_username(None, None, "sub-2")


# --- Sign-in --------------------------------------------------------------------------


async def test_first_sign_in_creates_account(maker, admin):
    result = await auth.oidc_sign_in(_identity(), "operator")
    assert result["success"] is True
    assert result["user"]["username"] == "jane"
    assert result["user"]["role"] == "operator"
    assert result["user"]["has_password"] is False

    user = await _user(maker, "jane")
    assert auth.has_usable_password(user.password_hash) is False
    identities = await _identities(maker)
    assert [(i.user_id, i.issuer, i.subject) for i in identities] == [(user.id, ISSUER, "sub-1")]
    assert identities[0].last_login_at is not None

    async with maker() as session:
        timezone_pref = (
            await session.execute(
                select(Preferences).where(
                    Preferences.user_id == user.id, Preferences.name == "timezone"
                )
            )
        ).scalar_one_or_none()
    assert timezone_pref is not None

    session_row = await _session_for(maker, result["token"])
    assert session_row.expires_at - session_row.created_at == timedelta(
        days=auth.OIDC_SESSION_TTL_DAYS
    )
    # The token works like any other session token.
    assert (await auth.authenticate_token(result["token"]))["username"] == "jane"


async def test_returning_user_gets_role_from_groups(maker, admin):
    await auth.oidc_sign_in(_identity(), "operator")
    first_login = (await _identities(maker))[0].last_login_at

    result = await auth.oidc_sign_in(_identity(), "admin")
    assert result["success"] is True
    assert result["user"]["role"] == "admin"
    assert len(await _identities(maker)) == 1
    assert (await _identities(maker))[0].last_login_at >= first_login

    result = await auth.oidc_sign_in(_identity(), "operator")
    assert result["user"]["role"] == "operator"


async def test_matching_ignores_username_and_email(maker, admin):
    await auth.oidc_sign_in(_identity(), "operator")
    # Same person, renamed at the provider: still the same account.
    result = await auth.oidc_sign_in(
        _identity(preferred_username="janet", email="janet@example.org"), "operator"
    )
    assert result["user"]["username"] == "jane"


async def test_no_role_is_refused(maker, admin):
    result = await auth.oidc_sign_in(_identity(), None)
    assert result == {"success": False, "error_code": oidc.ERROR_NO_ROLE}
    assert await _user(maker, "jane") is None


async def test_setup_required_is_refused(maker):
    result = await auth.oidc_sign_in(_identity(), "admin")
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_SETUP_REQUIRED}


async def test_disabled_user_is_refused(maker, admin):
    created = await auth.oidc_sign_in(_identity(), "operator")
    await auth.update_user(created["user"]["id"], is_active=False)
    result = await auth.oidc_sign_in(_identity(), "operator")
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_USER_DISABLED}


async def test_username_collision_is_refused(maker, admin):
    # An existing password account named "admin" must not be taken over by a provider
    # account that chose the same name.
    result = await auth.oidc_sign_in(_identity(preferred_username="admin"), "admin")
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_USERNAME_TAKEN}
    assert await _identities(maker) == []


async def test_simultaneous_first_sign_in_is_refused_not_crashed(maker, admin, monkeypatch):
    # Another sign-in for the same identity commits between our lookup and our insert:
    # the duplicate is caught at a flush, before the commit, and must not escape.
    await auth.oidc_sign_in(_identity(), "operator")

    async def nothing_found(*args, **kwargs):
        return None

    monkeypatch.setattr(auth, "_find_identity", nothing_found)
    result = await auth.oidc_sign_in(_identity(preferred_username="jane2"), "operator")
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_USERNAME_TAKEN}
    assert len(await _identities(maker)) == 1


async def test_last_admin_is_not_demoted(maker, admin):
    linked = await auth.oidc_link_identity(
        admin["user"]["id"], await _sid(maker, admin["token"]), _identity()
    )
    assert linked["success"] is True

    result = await auth.oidc_sign_in(_identity(), "operator")
    assert result["success"] is True
    assert result["user"]["role"] == "admin"


async def test_password_login_fails_cleanly_for_provider_account(maker, admin):
    await auth.oidc_sign_in(_identity(), "operator")
    result = await auth.login("jane", "!")
    assert result["success"] is False
    result = await auth.login("jane", "any-password")
    assert result["success"] is False


async def test_deleted_users_identity_can_sign_up_again(maker, admin):
    created = await auth.oidc_sign_in(_identity(), "operator")
    await auth.delete_user(created["user"]["id"], actor_user_id=admin["user"]["id"])
    assert await _identities(maker) == []

    again = await auth.oidc_sign_in(_identity(), "operator")
    assert again["success"] is True
    assert again["user"]["id"] != created["user"]["id"]


async def _remove_user_row_only(maker, user_id):
    """What a single-table restore of `users` leaves: the link stays, its user is gone."""
    async with maker() as session:
        await session.execute(delete(Users).where(Users.id == uuid.UUID(user_id)))
        await session.commit()


async def test_identity_left_behind_by_a_removed_user_does_not_block_sign_in(maker, admin):
    created = await auth.oidc_sign_in(_identity(), "operator")
    await _remove_user_row_only(maker, created["user"]["id"])
    assert len(await _identities(maker)) == 1

    again = await auth.oidc_sign_in(_identity(), "operator")
    assert again["success"] is True
    assert [str(row.user_id) for row in await _identities(maker)] == [again["user"]["id"]]


# --- Linking --------------------------------------------------------------------------


async def test_link_password_check(maker, admin):
    admin_id = admin["user"]["id"]
    assert await auth.oidc_confirm_link_password(admin_id, ADMIN_PASSWORD) is None
    assert await auth.oidc_confirm_link_password(None, ADMIN_PASSWORD) == (
        auth.OIDC_ERROR_SESSION_REQUIRED
    )
    assert await auth.oidc_confirm_link_password(admin_id, "wrong") == (
        auth.OIDC_ERROR_PASSWORD_INCORRECT
    )
    # The right password clears the count a wrong one left.
    assert await auth.oidc_confirm_link_password(admin_id, ADMIN_PASSWORD) is None
    assert (await _user(maker, "admin")).failed_login_count == 0


async def test_link_password_guesses_lock_like_sign_in(maker, admin):
    admin_id = admin["user"]["id"]
    for _ in range(5):
        assert await auth.oidc_confirm_link_password(admin_id, "wrong") == (
            auth.OIDC_ERROR_PASSWORD_INCORRECT
        )
    # Locked now: even the right password is refused until the lock runs out.
    assert await auth.oidc_confirm_link_password(admin_id, ADMIN_PASSWORD) == (
        auth.OIDC_ERROR_ACCOUNT_LOCKED
    )


async def test_link_password_check_refuses_an_account_without_a_password(maker, admin):
    created = await auth.oidc_sign_in(_identity(), "operator")
    assert await auth.oidc_confirm_link_password(created["user"]["id"], "") == (
        auth.OIDC_ERROR_PASSWORD_REQUIRED
    )


async def test_identity_left_behind_by_a_removed_user_does_not_block_a_link(maker, admin):
    created = await auth.oidc_sign_in(_identity(), "operator")
    await _remove_user_row_only(maker, created["user"]["id"])

    sid = await _sid(maker, admin["token"])
    result = await auth.oidc_link_identity(admin["user"]["id"], sid, _identity())
    assert result["success"] is True
    assert [str(row.user_id) for row in await _identities(maker)] == [admin["user"]["id"]]


async def test_password_user_can_link_and_then_sign_in_either_way(maker, admin):
    created = await auth.create_user("bob", "password123", "operator")
    bob_sid = await _login_sid(maker, "bob", "password123")
    result = await auth.oidc_link_identity(
        created["data"]["id"], bob_sid, _identity(subject="bob-sub")
    )
    assert result["success"] is True
    # Linking neither changes the role nor creates a session.
    assert result["user"]["role"] == "operator"
    assert "token" not in result

    via_provider = await auth.oidc_sign_in(_identity(subject="bob-sub"), "operator")
    assert via_provider["user"]["id"] == created["data"]["id"]
    assert (await auth.login("bob", "password123"))["success"] is True


async def test_link_refused_when_identity_belongs_to_someone_else(maker, admin):
    await auth.oidc_sign_in(_identity(), "operator")
    created = await auth.create_user("bob", "password123", "operator")
    bob_sid = await _login_sid(maker, "bob", "password123")
    result = await auth.oidc_link_identity(created["data"]["id"], bob_sid, _identity())
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_IDENTITY_IN_USE}


async def test_link_refused_when_already_linked_to_another_subject(maker, admin):
    sid = await _sid(maker, admin["token"])
    await auth.oidc_link_identity(admin["user"]["id"], sid, _identity(subject="one"))
    result = await auth.oidc_link_identity(admin["user"]["id"], sid, _identity(subject="two"))
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_ALREADY_LINKED}


async def test_link_is_idempotent_for_same_identity(maker, admin):
    sid = await _sid(maker, admin["token"])
    await auth.oidc_link_identity(admin["user"]["id"], sid, _identity())
    result = await auth.oidc_link_identity(admin["user"]["id"], sid, _identity())
    assert result["success"] is True
    assert len(await _identities(maker)) == 1


async def test_link_refused_without_session(maker, admin):
    result = await auth.oidc_link_identity(None, None, _identity())
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_SESSION_REQUIRED}


async def test_link_refused_after_logout_during_round_trip(maker, admin):
    # The session that started the link was logged out before the provider answered.
    sid = await _sid(maker, admin["token"])
    await auth.logout(admin["token"])
    result = await auth.oidc_link_identity(admin["user"]["id"], sid, _identity())
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_SESSION_REQUIRED}
    assert await _identities(maker) == []


# --- Removing a link ------------------------------------------------------------------


async def _linked_admin(maker, admin):
    admin_id = admin["user"]["id"]
    linked = await auth.oidc_link_identity(
        admin_id, await _sid(maker, admin["token"]), _identity(subject="sub-admin")
    )
    assert linked["success"] is True
    return admin_id


async def test_unlink_removes_the_link_and_signs_the_account_out(maker, admin):
    admin_id = await _linked_admin(maker, admin)

    result = await auth.unlink_user_identity(admin_id, actor_user_id=admin_id)

    assert result["success"] is True
    assert result["data"]["has_identity"] is False
    assert await _identities(maker) == []
    assert await auth.authenticate_token(admin["token"]) is None
    assert (await _session_for(maker, admin["token"])).revoke_reason == "identity_unlinked"
    # The provider account no longer leads here, and the password still does.
    again = await auth.oidc_sign_in(
        _identity(subject="sub-admin", preferred_username="admin"), "admin"
    )
    assert again["error_code"] == auth.OIDC_ERROR_USERNAME_TAKEN
    assert (await auth.login("admin", ADMIN_PASSWORD))["success"] is True


async def test_unlink_is_refused_when_it_is_the_only_way_in(maker, admin):
    signed_in = await auth.oidc_sign_in(_identity(), "operator")
    result = await auth.unlink_user_identity(signed_in["user"]["id"])
    assert result["success"] is False
    assert "Set a password" in result["error"]
    assert len(await _identities(maker)) == 1
    assert await auth.authenticate_token(signed_in["token"]) is not None


async def test_unlink_without_a_link_or_user_is_refused(maker, admin):
    unlinked = await auth.unlink_user_identity(admin["user"]["id"])
    assert unlinked == {"success": False, "error": "No provider account is linked."}
    missing = await auth.unlink_user_identity(str(uuid.uuid4()))
    assert missing == {"success": False, "error": "User not found."}
    assert await auth.authenticate_token(admin["token"]) is not None


async def test_password_reset_removes_the_link(maker, admin):
    # Someone who knew the old password could have linked their own provider account.
    admin_id = await _linked_admin(maker, admin)
    result = await auth.reset_user_password(admin_id, secrets.token_urlsafe(12))
    assert result["data"]["has_identity"] is False
    assert await _identities(maker) == []


async def test_first_password_for_a_provider_account_keeps_the_link(maker, admin):
    signed_in = await auth.oidc_sign_in(_identity(), "operator")
    result = await auth.reset_user_password(signed_in["user"]["id"], secrets.token_urlsafe(12))
    assert result["data"]["has_identity"] is True
    again = await auth.oidc_sign_in(_identity(), "operator")
    assert again["user"]["id"] == signed_in["user"]["id"]


# --- Re-authentication ----------------------------------------------------------------


async def test_reauth_swaps_in_fresh_session(maker, admin):
    first = await auth.oidc_sign_in(_identity(), "operator")
    old_session = await _session_for(maker, first["token"])

    result = await auth.oidc_reauthenticate(
        first["user"]["id"], str(old_session.id), _identity(), "operator"
    )
    assert result["success"] is True
    assert result["token"] != first["token"]
    assert await auth.authenticate_token(first["token"]) is None
    assert (await auth.authenticate_token(result["token"]))["username"] == "jane"
    assert (await _session_for(maker, first["token"])).revoke_reason == "reauth"


async def test_reauth_refused_for_another_identity(maker, admin):
    first = await auth.oidc_sign_in(_identity(), "operator")
    await auth.oidc_sign_in(_identity(subject="sub-2", preferred_username="mallory"), "operator")
    result = await auth.oidc_reauthenticate(
        first["user"]["id"],
        await _sid(maker, first["token"]),
        _identity(subject="sub-2"),
        "operator",
    )
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_IDENTITY_MISMATCH}


async def test_reauth_refused_for_revoked_session(maker, admin):
    # A revoked session must not be revived by finishing a reauth started before it.
    first = await auth.oidc_sign_in(_identity(), "operator")
    sid = await _sid(maker, first["token"])
    await auth.logout(first["token"])
    result = await auth.oidc_reauthenticate(first["user"]["id"], sid, _identity(), "operator")
    assert result == {"success": False, "error_code": auth.OIDC_ERROR_SESSION_REQUIRED}


async def _session_count(maker, user_id):
    async with maker() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(AuthSessions)
                .where(AuthSessions.user_id == auth._to_uuid(user_id))
            )
        ).scalar_one()


async def test_reauth_refused_after_removal_from_groups(maker, admin, monkeypatch):
    # Confirming at the provider must not renew access the provider has taken away.
    first = await auth.oidc_sign_in(_identity(), "admin")
    before = await _session_for(maker, first["token"])
    user_id = first["user"]["id"]

    result = await auth.oidc_reauthenticate(user_id, str(before.id), _identity(), None)
    assert result == {"success": False, "error_code": oidc.ERROR_NO_ROLE}

    # The session they already had is left exactly as it was, and no other was made.
    after = await _session_for(maker, first["token"])
    assert after.revoked_at is None
    assert after.expires_at == before.expires_at
    assert await _session_count(maker, user_id) == 1
    assert (await auth.authenticate_token(first["token"]))["role"] == "admin"

    # It still ends when it was always going to.
    expiry = before.expires_at
    monkeypatch.setattr(auth, "_utcnow", lambda: expiry + timedelta(seconds=1))
    assert await auth.authenticate_token(first["token"]) is None


async def test_reauth_applies_role_change(maker, admin):
    first = await auth.oidc_sign_in(_identity(), "admin")
    sid = await _sid(maker, first["token"])
    result = await auth.oidc_reauthenticate(first["user"]["id"], sid, _identity(), "operator")
    assert result["success"] is True
    assert result["user"]["role"] == "operator"
    assert (await auth.authenticate_token(result["token"]))["role"] == "operator"


async def test_reauth_keeps_last_active_admin(maker, admin):
    await auth.oidc_sign_in(_identity(), "admin")
    # The password admin is disabled, leaving the provider account as the only admin.
    disabled = await auth.update_user((await _user(maker, "admin")).id, is_active=False)
    assert disabled["success"] is True
    first = await auth.oidc_sign_in(_identity(), "admin")
    sid = await _sid(maker, first["token"])
    result = await auth.oidc_reauthenticate(first["user"]["id"], sid, _identity(), "operator")
    assert result["success"] is True
    assert result["user"]["role"] == "admin"


# --- API tokens for accounts without a password ---------------------------------------


@pytest.fixture
def token_maker(maker, monkeypatch):
    monkeypatch.setattr(apitokens, "AsyncSessionLocal", maker)
    return maker


async def _confirmed_sign_in(maker):
    """Sign in through the provider, then confirm there again as the token dialog does."""
    signed_in = await auth.oidc_sign_in(_identity(), "operator")
    confirmed = await auth.oidc_reauthenticate(
        signed_in["user"]["id"], await _sid(maker, signed_in["token"]), _identity(), "operator"
    )
    assert confirmed["success"] is True
    return confirmed


async def test_provider_account_can_create_token_after_confirming(token_maker, admin):
    confirmed = await _confirmed_sign_in(token_maker)
    created = await apitokens.create_token(
        confirmed["user"]["id"],
        "",
        "Automation",
        ["station:read"],
        session_id=await _sid(token_maker, confirmed["token"]),
    )
    assert created["token"].startswith(apitokens.TOKEN_PREFIX)


async def test_ordinary_provider_sign_in_is_not_a_confirmation(token_maker, admin):
    # The provider may have answered it without asking for anything, however recent it is.
    signed_in = await auth.oidc_sign_in(_identity(), "operator")
    with pytest.raises(apitokens.ReauthRequired):
        await apitokens.create_token(
            signed_in["user"]["id"],
            "",
            "Automation",
            ["station:read"],
            session_id=await _sid(token_maker, signed_in["token"]),
        )


async def test_provider_account_with_old_confirmation_must_confirm_again(token_maker, admin):
    confirmed = await _confirmed_sign_in(token_maker)
    async with token_maker() as session:
        session_row = (
            await session.execute(
                select(AuthSessions).where(
                    AuthSessions.token_hash == auth._hash_token(confirmed["token"])
                )
            )
        ).scalar_one()
        session_row.reauthenticated_at = session_row.reauthenticated_at - timedelta(
            minutes=apitokens.FRESH_SESSION_MINUTES + 1
        )
        await session.commit()
        old_session_id = str(session_row.id)

    for session_id in (old_session_id, None, "not-a-uuid"):
        with pytest.raises(apitokens.ReauthRequired):
            await apitokens.create_token(
                confirmed["user"]["id"], "", "Automation", ["station:read"], session_id=session_id
            )


async def test_another_users_fresh_session_does_not_count(token_maker, admin):
    signed_in = await auth.oidc_sign_in(_identity(), "operator")
    admin_session = await _session_for(token_maker, admin["token"])
    with pytest.raises(apitokens.ReauthRequired):
        await apitokens.create_token(
            signed_in["user"]["id"], "", "X", ["station:read"], session_id=str(admin_session.id)
        )


async def test_password_account_token_creation_is_unchanged(token_maker, admin):
    admin_session = await _session_for(token_maker, admin["token"])
    # A fresh session is not a substitute for the password on a password account.
    with pytest.raises(ValueError, match="Incorrect password."):
        await apitokens.create_token(
            admin["user"]["id"], "", "X", ["station:read"], session_id=str(admin_session.id)
        )
    created = await apitokens.create_token(
        admin["user"]["id"], ADMIN_PASSWORD, "X", ["station:read"]
    )
    assert created["token"]


async def test_token_handler_returns_reauth_code(token_maker, admin):
    signed_in = await auth.oidc_sign_in(_identity(), "operator")
    # The dispatcher normally sets this from the revalidated socket session.
    reset = dispatcher._auth_context_var.set(
        {"user_id": signed_in["user"]["id"], "session_id": None, "role": "operator"}
    )
    try:
        reply = await token_handlers.create_token(
            None, {"name": "X", "password": "", "scopes": ["station:read"]}, None, "sid"
        )
    finally:
        dispatcher._auth_context_var.reset(reset)
    assert reply["success"] is False
    assert reply["error_code"] == apitokens.ReauthRequired.error_code
