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

"""HTTP tests for the provider sign-in routes, end to end against a fake provider."""

import secrets
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from common import auth, oidc
from server import startup
from tests.testoidc import CLIENT_ID, ISSUER, FakeProvider, _rsa_private

pytestmark = pytest.mark.unit

APP_BASE = "https://gs.example"
# Made up on each run for the test admin; the link tests have to type it again.
ADMIN_PASSWORD = secrets.token_urlsafe(12)


@pytest.fixture(scope="module")
def signer():
    return _rsa_private()


@pytest.fixture
def maker(db_engine, monkeypatch):
    session_maker = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(auth, "AsyncSessionLocal", session_maker)
    auth._set_setup_cache(True)
    return session_maker


@pytest.fixture
async def admin(maker):
    result = await auth.bootstrap_admin("admin", ADMIN_PASSWORD)
    await auth.is_setup_required(force_refresh=True)
    return result


@pytest.fixture
def provider(signer, monkeypatch):
    fake = FakeProvider(signer)
    oidc.reset_caches()
    monkeypatch.setattr(
        oidc,
        "http_client_factory",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )
    yield fake
    oidc.reset_caches()


@pytest.fixture
def settings(monkeypatch):
    """Turn provider sign-in on, as an admin would in the app settings."""

    def apply(**overrides):
        values = {
            "oidc_enabled": True,
            "oidc_issuer_url": ISSUER,
            "oidc_client_id": CLIENT_ID,
            "oidc_client_secret": "",
            "oidc_admin_group": "gs-admins",
            "oidc_operator_group": "gs-operators",
            "oidc_redirect_base_url": "",
        }
        values.update(overrides)
        for key, value in values.items():
            monkeypatch.setattr(oidc.arguments, key, value, raising=False)

    apply()
    return apply


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=startup.app), base_url=APP_BASE)


async def _start(client, provider, intent="signin", password=None):
    body = {"intent": intent}
    if password is not None:
        body["password"] = password
    response = await client.post("/api/auth/oidc/start", json=body)
    assert response.status_code == 200, response.text
    query = parse_qs(urlsplit(response.json()["authorization_url"]).query)
    # The fake provider must put the flow's nonce in the token it signs.
    provider.nonce = query["nonce"][0]
    return query


async def _callback(client, **params):
    return await client.get("/api/auth/oidc/callback", params=params)


def _redirect_query(response):
    assert response.status_code == 303
    location = urlsplit(response.headers["location"])
    assert location.path == "/"
    return {key: values[0] for key, values in parse_qs(location.query).items()}


async def test_status_reports_feature_off_and_routes_refuse(maker, admin, monkeypatch):
    monkeypatch.setattr(oidc.arguments, "oidc_enabled", False, raising=False)
    async with _client() as client:
        status = (await client.get("/api/auth/status")).json()
        assert status["oidc_enabled"] is False
        response = await client.post("/api/auth/oidc/start", json={"intent": "signin"})
        assert response.status_code == 404
        assert response.json()["detail"] == oidc.ERROR_DISABLED
        callback = await _callback(client, code="x", state="y")
        assert _redirect_query(callback) == {"oidc_error": oidc.ERROR_FLOW_INVALID}


async def test_status_never_exposes_provider_details(maker, admin, settings):
    settings(oidc_client_secret="very-private-value")
    async with _client() as client:
        response = await client.get("/api/auth/status")
    assert response.json()["oidc_enabled"] is True
    for private in (ISSUER, CLIENT_ID, "very-private-value", "gs-admins"):
        assert private not in response.text


async def test_sign_in_end_to_end(maker, admin, settings, provider):
    async with _client() as client:
        query = await _start(client, provider)
        assert query["redirect_uri"] == [f"{APP_BASE}/api/auth/oidc/callback"]
        assert client.cookies.get("gs_oidc_flow")

        callback = await _callback(client, code="code-1", state=query["state"][0])
        assert _redirect_query(callback) == {"oidc": "signin"}
        set_cookies = callback.headers.get_list("set-cookie")
        session_cookie = next(c for c in set_cookies if c.startswith("gs_session="))
        assert "Max-Age=86400" in session_cookie
        assert "HttpOnly" in session_cookie and "SameSite=strict" in session_cookie
        assert any(c.startswith("gs_oidc_flow=") and "Max-Age=0" in c for c in set_cookies)

        status = (await client.get("/api/auth/status")).json()
    assert status["authenticated"] is True
    assert status["user"]["username"] == "jane"
    assert status["user"]["role"] == "operator"
    assert status["user"]["has_password"] is False
    assert status["user"]["has_identity"] is True


async def test_callback_is_single_use(maker, admin, settings, provider):
    async with _client() as client:
        query = await _start(client, provider)
        flow_cookie = client.cookies.get("gs_oidc_flow")
        await _callback(client, code="code-1", state=query["state"][0])
        # Replaying the same flow cookie and state fails.
        client.cookies.set("gs_oidc_flow", flow_cookie, path="/api/auth/oidc")
        replay = await _callback(client, code="code-1", state=query["state"][0])
    assert _redirect_query(replay) == {"oidc_error": oidc.ERROR_FLOW_INVALID}


async def test_wrong_state_sets_no_session(maker, admin, settings, provider):
    async with _client() as client:
        await _start(client, provider)
        callback = await _callback(client, code="code-1", state="forged")
    assert _redirect_query(callback) == {"oidc_error": oidc.ERROR_FLOW_INVALID}
    assert not any(c.startswith("gs_session=") for c in callback.headers.get_list("set-cookie"))


async def test_cancel_at_provider(maker, admin, settings, provider):
    async with _client() as client:
        query = await _start(client, provider)
        callback = await _callback(client, error="access_denied", state=query["state"][0])
    assert _redirect_query(callback) == {"oidc_error": oidc.ERROR_CANCELLED}


async def test_person_in_no_group_is_refused(maker, admin, settings, provider):
    provider.claims_override = {"groups": ["someone-elses-group"]}
    async with _client() as client:
        query = await _start(client, provider)
        callback = await _callback(client, code="code-1", state=query["state"][0])
    assert _redirect_query(callback) == {"oidc_error": oidc.ERROR_NO_ROLE}


@pytest.mark.parametrize(
    "groups_before, groups_now, outcome, role_after",
    [
        # Removed from both mapped groups: refused, and the old session is all they keep.
        (["gs-admins"], ["someone-elses-group"], {"oidc_error": oidc.ERROR_NO_ROLE}, "admin"),
        (["gs-admins"], ["gs-operators"], {"oidc": "reauth"}, "operator"),
        (["gs-admins"], ["gs-admins"], {"oidc": "reauth"}, "admin"),
        # In both groups: admin wins.
        (["gs-operators"], ["gs-operators", "gs-admins"], {"oidc": "reauth"}, "admin"),
    ],
)
async def test_confirming_at_the_provider_follows_the_groups(
    maker, admin, settings, provider, groups_before, groups_now, outcome, role_after
):
    async with _client() as client:
        provider.claims_override = {"groups": groups_before}
        query = await _start(client, provider)
        signed_in = await _callback(client, code="code-1", state=query["state"][0])
        assert _redirect_query(signed_in) == {"oidc": "signin"}
        session_before = client.cookies.get("gs_session")

        provider.claims_override = {"groups": groups_now, "auth_time": int(time.time())}
        query = await _start(client, provider, intent="reauth")
        confirmed = await _callback(client, code="code-2", state=query["state"][0])
        assert _redirect_query(confirmed) == outcome
        fresh_session = any(
            c.startswith("gs_session=") for c in confirmed.headers.get_list("set-cookie")
        )
        assert fresh_session is ("oidc" in outcome)
        if not fresh_session:
            assert client.cookies.get("gs_session") == session_before

        status = (await client.get("/api/auth/status")).json()
    assert status["authenticated"] is True
    assert status["user"]["role"] == role_after


async def test_unreachable_provider_on_start(maker, admin, settings, provider):
    provider.unreachable = True
    async with _client() as client:
        response = await client.post("/api/auth/oidc/start", json={"intent": "signin"})
    assert response.status_code == 502
    assert response.json()["detail"] == oidc.ERROR_PROVIDER


async def test_start_refused_during_setup(maker, settings, provider):
    async with _client() as client:
        response = await client.post("/api/auth/oidc/start", json={"intent": "signin"})
    assert response.status_code == 400
    assert response.json()["detail"] == auth.OIDC_ERROR_SETUP_REQUIRED


async def test_link_requires_a_session(maker, admin, settings, provider):
    async with _client() as client:
        response = await client.post("/api/auth/oidc/start", json={"intent": "link"})
    assert response.status_code == 401
    assert response.json()["detail"] == auth.OIDC_ERROR_SESSION_REQUIRED


async def test_link_requires_the_current_password(maker, admin, settings, provider):
    async with _client() as client:
        client.cookies.set("gs_session", admin["token"])
        missing = await client.post("/api/auth/oidc/start", json={"intent": "link"})
        wrong = await client.post(
            "/api/auth/oidc/start", json=dict(intent="link", password="not-" + ADMIN_PASSWORD)
        )
    for response in (missing, wrong):
        assert response.status_code == 403
        assert response.json()["detail"] == auth.OIDC_ERROR_PASSWORD_INCORRECT
        # Refused before a flow exists, so nothing can come back from the provider.
        assert "set-cookie" not in response.headers


async def test_password_user_links_then_signs_in_with_provider(maker, admin, settings, provider):
    provider.claims_override = {"groups": ["gs-admins"], "preferred_username": "admin-at-idp"}
    async with _client() as client:
        client.cookies.set("gs_session", admin["token"])
        query = await _start(client, provider, "link", ADMIN_PASSWORD)
        # The session cookie is not sent back on the provider's redirect.
        client.cookies.delete("gs_session")
        callback = await _callback(client, code="code-1", state=query["state"][0])
        assert _redirect_query(callback) == {"oidc": "link"}
        assert not any(c.startswith("gs_session=") for c in callback.headers.get_list("set-cookie"))

        query = await _start(client, provider)
        callback = await _callback(client, code="code-1", state=query["state"][0])
        assert _redirect_query(callback) == {"oidc": "signin"}
        status = (await client.get("/api/auth/status")).json()
    assert status["user"]["user_id"] == admin["user"]["id"]
    assert status["user"]["has_password"] is True
    assert status["user"]["has_identity"] is True


async def test_redirect_base_url_override(maker, admin, settings, provider):
    settings(oidc_redirect_base_url="https://public.example")
    async with _client() as client:
        query = await _start(client, provider)
    assert query["redirect_uri"] == ["https://public.example/api/auth/oidc/callback"]
