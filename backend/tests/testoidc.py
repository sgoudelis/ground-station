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

"""Tests for the OpenID Connect provider client, against a fake provider."""

import asyncio
import base64
import hashlib
import json
import time
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from common import oidc

pytestmark = pytest.mark.unit

IDP = "https://idp.example"
ISSUER = f"{IDP}/application/o/gs/"
CLIENT_ID = "ground-station"
REDIRECT_URI = "https://gs.example/api/auth/oidc/callback"
# Paths the fake provider serves, besides discovery.
ENDPOINT_PATHS = {
    "authorization_endpoint": "/authorize",
    "token_endpoint": "/token",
    "userinfo_endpoint": "/userinfo",
    "jwks_uri": "/jwks",
}


def _rsa_private():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def signer():
    return _rsa_private()


@pytest.fixture(scope="module")
def other_signer():
    return _rsa_private()


def _public_jwk(private, kid: str) -> Dict[str, Any]:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return jwk


class FakeProvider:
    """Serves discovery, keys, the token endpoint and userinfo over httpx.MockTransport."""

    def __init__(self, signer):
        self.signer = signer
        self.kid = "kid-1"
        self.jwks_entries = [_public_jwk(signer, self.kid)]
        self.discovery_issuer = ISSUER
        self.claims_override: Dict[str, Any] = {}
        self.drop_claims: set = set()
        self.id_token: Optional[str] = None  # set to serve a hand-made token
        self.token_status = 200
        self.userinfo: Optional[Dict[str, Any]] = None
        self.unreachable = False
        self.requests: list = []
        self.jwks_fetches = 0
        self.nonce: Optional[str] = None
        self.signing_algorithms: Optional[list] = None  # advertised in discovery when set

    def claims(self) -> Dict[str, Any]:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": "user-sub-1",
            "iat": now,
            "exp": now + 300,
            "nonce": self.nonce,
            "preferred_username": "jane",
            "email": "jane@example.org",
            "groups": ["gs-operators"],
        }
        claims.update(self.claims_override)
        for name in self.drop_claims:
            claims.pop(name, None)
        return claims

    def sign(self, claims, signer=None, kid=None, algorithm="RS256"):
        # kid="" leaves the key id out of the header.
        return jwt.encode(
            claims,
            signer if signer is not None else self.signer,
            algorithm=algorithm,
            headers={} if kid == "" else {"kid": kid or self.kid},
        )

    def discovery(self) -> Dict[str, Any]:
        document = {name: IDP + path for name, path in ENDPOINT_PATHS.items()}
        document["issuer"] = self.discovery_issuer
        if self.signing_algorithms is not None:
            document["id_token_signing_alg_values_supported"] = self.signing_algorithms
        return document

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.unreachable:
            raise httpx.ConnectError("no route", request=request)
        path = request.url.path
        if path == "/application/o/gs/.well-known/openid-configuration":
            return httpx.Response(200, json=self.discovery())
        if path == ENDPOINT_PATHS["jwks_uri"]:
            self.jwks_fetches += 1
            return httpx.Response(200, json={"keys": self.jwks_entries})
        if path == ENDPOINT_PATHS["token_endpoint"]:
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            id_token = self.id_token or self.sign(self.claims())
            return httpx.Response(200, json={"id_token": id_token, "access_token": "access-1"})
        if path == ENDPOINT_PATHS["userinfo_endpoint"]:
            return httpx.Response(200, json=self.userinfo or {})
        return httpx.Response(404)

    def requests_to(self, name: str) -> list:
        return [r for r in self.requests if r.url.path == ENDPOINT_PATHS[name]]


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


def _config(**overrides) -> oidc.OidcConfig:
    values = {
        "enabled": True,
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "client_secret": "",
        "admin_group": "gs-admins",
        "operator_group": "gs-operators",
    }
    values.update(overrides)
    return oidc.OidcConfig(**values)


async def _start(provider, config=None, intent=oidc.INTENT_SIGNIN):
    config = config or _config()
    flow_id, url = await oidc.begin(config, intent, REDIRECT_URI)
    query = parse_qs(urlsplit(url).query)
    flow = oidc.pop_flow(flow_id)
    provider.nonce = flow.nonce
    return config, flow, query


async def _sign_in(provider, config=None):
    config, flow, query = await _start(provider, config)
    return await oidc.complete(config, flow, "code-1", query["state"][0])


async def _expect_error(coro, code: str, reason: str):
    with pytest.raises(oidc.OidcError) as caught:
        await coro
    assert (caught.value.code, caught.value.reason) == (code, reason)


# --- Starting the flow ----------------------------------------------------------------


async def test_begin_builds_pkce_authorization_url(provider):
    flow_id, url = await oidc.begin(_config(), oidc.INTENT_SIGNIN, REDIRECT_URI)
    parts = urlsplit(url)
    query = {name: values[0] for name, values in parse_qs(parts.query).items()}
    flow = oidc.pop_flow(flow_id)

    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == IDP + "/authorize"
    assert query["response_type"] == "code"
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == REDIRECT_URI
    assert query["scope"] == "openid profile email"
    assert query["state"] == flow.state
    assert query["nonce"] == flow.nonce
    assert query["code_challenge_method"] == "S256"
    expected = base64.urlsafe_b64encode(hashlib.sha256(flow.code_verifier.encode()).digest())
    assert query["code_challenge"] == expected.rstrip(b"=").decode()
    assert "prompt" not in query


async def test_reauth_asks_provider_for_fresh_login(provider):
    _, url = await oidc.begin(_config(), oidc.INTENT_REAUTH, REDIRECT_URI, user_id="u1")
    query = parse_qs(urlsplit(url).query)
    assert query["prompt"] == ["login"]
    assert query["max_age"] == ["0"]


async def _reauth(provider):
    config, flow, query = await _start(provider, intent=oidc.INTENT_REAUTH)
    return oidc.complete(config, flow, "code-1", query["state"][0])


async def test_reauth_accepts_a_login_made_after_the_start(provider):
    provider.claims_override = {"auth_time": int(time.time())}
    identity = await (await _reauth(provider))
    assert identity.subject == "user-sub-1"


async def test_reauth_needs_auth_time(provider):
    # Without auth_time nothing shows the provider really asked the person again.
    await _expect_error(await _reauth(provider), oidc.ERROR_TOKEN_INVALID, "missing_auth_time")


async def test_reauth_refuses_an_old_login(provider):
    # A provider that ignored prompt=login hands back the earlier single sign-on.
    provider.claims_override = {"auth_time": int(time.time()) - 3600}
    await _expect_error(await _reauth(provider), oidc.ERROR_TOKEN_INVALID, "stale_auth_time")


async def test_signin_does_not_need_auth_time(provider):
    assert (await _sign_in(provider)).subject == "user-sub-1"


async def test_begin_refuses_when_disabled(provider):
    await _expect_error(
        oidc.begin(_config(enabled=False), oidc.INTENT_SIGNIN, REDIRECT_URI),
        oidc.ERROR_DISABLED,
        "not_configured",
    )
    assert provider.requests == []


async def test_begin_refuses_unknown_intent(provider):
    await _expect_error(
        oidc.begin(_config(), "admin", REDIRECT_URI), oidc.ERROR_FLOW_INVALID, "unknown_intent"
    )


async def _begin_from(client):
    return (await oidc.begin(_config(), oidc.INTENT_SIGNIN, REDIRECT_URI, client=client))[0]


async def test_one_client_only_pushes_out_its_own_flows(provider, monkeypatch):
    monkeypatch.setattr(oidc, "_max_flows_per_client", 2)
    someone_else = await _begin_from("192.0.2.9")
    spammed = [await _begin_from("192.0.2.1") for _ in range(5)]
    # The spamming client keeps only its newest flows...
    with pytest.raises(oidc.OidcError):
        oidc.pop_flow(spammed[0])
    assert oidc.pop_flow(spammed[-1]).client == "192.0.2.1"
    # ...and the other person's sign-in is untouched.
    assert oidc.pop_flow(someone_else).client == "192.0.2.9"


async def test_full_flow_store_refuses_instead_of_evicting(provider, monkeypatch):
    monkeypatch.setattr(oidc, "_max_pending_flows", 3)
    first = await _begin_from("192.0.2.1")
    await _begin_from("192.0.2.2")
    await _begin_from("192.0.2.3")
    await _expect_error(_begin_from("192.0.2.4"), oidc.ERROR_BUSY, "too_many_pending_flows")
    assert oidc.pop_flow(first).client == "192.0.2.1"


async def test_full_flow_store_refuses_before_asking_the_provider(provider, monkeypatch):
    monkeypatch.setattr(oidc, "_max_pending_flows", 1)
    await _begin_from("192.0.2.1")
    oidc._metadata_cache.clear()
    seen = len(provider.requests)
    await _expect_error(_begin_from("192.0.2.2"), oidc.ERROR_BUSY, "too_many_pending_flows")
    assert len(provider.requests) == seen


async def test_sign_ins_started_together_share_one_discovery_fetch(provider, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    fetch = oidc._fetch_metadata
    fetches = 0

    async def _slow(issuer):
        nonlocal fetches
        fetches += 1
        started.set()
        await release.wait()
        return await fetch(issuer)

    monkeypatch.setattr(oidc, "_fetch_metadata", _slow)
    waiting = [asyncio.create_task(_begin_from(f"192.0.2.{n}")) for n in range(1, 6)]
    await started.wait()
    release.set()
    assert len(await asyncio.gather(*waiting)) == 5
    assert fetches == 1


async def test_failed_discovery_is_not_retried_at_once(provider, monkeypatch):
    provider.unreachable = True
    for _ in range(3):
        await _expect_error(
            _begin_from("192.0.2.1"), oidc.ERROR_PROVIDER, "unreachable:ConnectError"
        )
    assert len(provider.requests) == 1

    # Once the failure has aged out the provider is asked again.
    provider.unreachable = False
    monkeypatch.setattr(oidc, "_metadata_failure_seconds", 0)
    assert await _begin_from("192.0.2.1")
    assert len(provider.requests) == 2


# --- Flow lookup ----------------------------------------------------------------------


def test_missing_flow_cookie_is_refused():
    with pytest.raises(oidc.OidcError) as caught:
        oidc.pop_flow(None)
    assert caught.value.reason == "missing_flow_cookie"


async def test_flow_is_single_use(provider):
    flow_id, _ = await oidc.begin(_config(), oidc.INTENT_SIGNIN, REDIRECT_URI)
    oidc.pop_flow(flow_id)
    with pytest.raises(oidc.OidcError) as caught:
        oidc.pop_flow(flow_id)
    assert (caught.value.code, caught.value.reason) == (oidc.ERROR_FLOW_INVALID, "unknown_flow")


async def test_expired_flow_is_refused(provider, monkeypatch):
    flow_id, _ = await oidc.begin(_config(), oidc.INTENT_SIGNIN, REDIRECT_URI)
    later = time.monotonic() + oidc.FLOW_LIFETIME_SECONDS + 1
    monkeypatch.setattr(oidc.time, "monotonic", lambda: later)
    with pytest.raises(oidc.OidcError) as caught:
        oidc.pop_flow(flow_id)
    assert caught.value.reason == "expired_flow"


# --- Completing the flow --------------------------------------------------------------


async def test_happy_path_returns_identity(provider):
    identity = await _sign_in(provider)
    assert identity == oidc.OidcIdentity(
        issuer=ISSUER,
        subject="user-sub-1",
        groups=["gs-operators"],
        preferred_username="jane",
        email="jane@example.org",
    )


async def test_public_client_sends_verifier_and_client_id(provider):
    config, flow, query = await _start(provider)
    await oidc.complete(config, flow, "code-1", query["state"][0])
    token_request = provider.requests_to("token_endpoint")[0]
    form = {name: values[0] for name, values in parse_qs(token_request.content.decode()).items()}
    assert form == {
        "grant_type": "authorization_code",
        "code": "code-1",
        "redirect_uri": REDIRECT_URI,
        "code_verifier": flow.code_verifier,
        "client_id": CLIENT_ID,
    }
    assert "authorization" not in token_request.headers


async def test_confidential_client_uses_basic_auth(provider):
    client_secret = "abc:/+"
    await _sign_in(provider, _config(client_secret=client_secret))
    token_request = provider.requests_to("token_endpoint")[0]
    assert "client_secret" not in parse_qs(token_request.content.decode())
    # Both parts are form-encoded before base64 (RFC 6749 2.3.1).
    expected = base64.b64encode(b"ground-station:abc%3A%2F%2B").decode()
    assert token_request.headers["authorization"] == f"Basic {expected}"


async def test_wrong_state_is_refused(provider):
    config, flow, _ = await _start(provider)
    await _expect_error(
        oidc.complete(config, flow, "code-1", "not-the-state"),
        oidc.ERROR_FLOW_INVALID,
        "state_mismatch",
    )
    assert provider.requests_to("token_endpoint") == []


async def test_missing_code_is_refused(provider):
    config, flow, query = await _start(provider)
    await _expect_error(
        oidc.complete(config, flow, None, query["state"][0]), oidc.ERROR_PROVIDER, "missing_code"
    )


async def test_token_endpoint_error_is_refused(provider):
    provider.token_status = 400
    config, flow, query = await _start(provider)
    await _expect_error(
        oidc.complete(config, flow, "code-1", query["state"][0]),
        oidc.ERROR_PROVIDER,
        "token_endpoint_http_400",
    )


async def test_discovery_issuer_mismatch_is_refused(provider):
    provider.discovery_issuer = "https://evil.example/"
    await _expect_error(
        oidc.begin(_config(), oidc.INTENT_SIGNIN, REDIRECT_URI),
        oidc.ERROR_PROVIDER,
        "discovery_issuer_mismatch",
    )


async def test_unreachable_provider_is_refused(provider):
    provider.unreachable = True
    await _expect_error(
        oidc.begin(_config(), oidc.INTENT_SIGNIN, REDIRECT_URI),
        oidc.ERROR_PROVIDER,
        "unreachable:ConnectError",
    )


async def test_plain_http_issuer_is_refused_except_localhost(provider):
    await _expect_error(
        oidc.get_metadata("http://idp.example/"), oidc.ERROR_PROVIDER, "insecure_issuer"
    )
    await _expect_error(
        oidc.get_metadata("http://127.0.0.1.evil.example/"), oidc.ERROR_PROVIDER, "insecure_issuer"
    )


# --- Connection test from the settings screen -----------------------------------------


async def test_check_provider_reports_a_usable_provider(provider):
    provider.signing_algorithms = ["RS256", "HS256"]

    result = await oidc.check_provider(f" {ISSUER} ")

    assert result == {"issuer": ISSUER, "algorithms": ["RS256"]}
    assert len(provider.requests_to("jwks_uri")) == 1


async def test_check_provider_accepts_a_provider_that_lists_no_algorithms(provider):
    assert await oidc.check_provider(ISSUER) == {"issuer": ISSUER, "algorithms": []}


async def test_check_provider_caches_nothing(provider):
    await oidc.check_provider(ISSUER)
    provider.discovery_issuer = "https://evil.example/"

    # A second test sees the provider as it is now, and so does the next sign-in.
    await _expect_error(
        oidc.check_provider(ISSUER), oidc.ERROR_PROVIDER, "discovery_issuer_mismatch"
    )
    await _expect_error(oidc.get_metadata(ISSUER), oidc.ERROR_PROVIDER, "discovery_issuer_mismatch")


async def test_check_provider_refuses_a_provider_that_only_signs_with_a_shared_secret(provider):
    provider.signing_algorithms = ["HS256"]
    await _expect_error(oidc.check_provider(ISSUER), oidc.ERROR_PROVIDER, "no_supported_algorithm")


async def test_check_provider_refuses_a_provider_with_no_keys(provider):
    provider.jwks_entries = []
    await _expect_error(oidc.check_provider(ISSUER), oidc.ERROR_PROVIDER, "invalid_jwks")


async def test_check_provider_reports_what_is_wrong_with_the_address(provider):
    await _expect_error(oidc.check_provider("  "), oidc.ERROR_PROVIDER, "missing_issuer")
    await _expect_error(
        oidc.check_provider("http://idp.example/"), oidc.ERROR_PROVIDER, "insecure_issuer"
    )
    provider.unreachable = True
    await _expect_error(
        oidc.check_provider(ISSUER), oidc.ERROR_PROVIDER, "unreachable:ConnectError"
    )


async def test_check_provider_runs_one_test_at_a_time(provider, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    fetch = oidc._fetch_metadata

    async def _slow(issuer):
        started.set()
        await release.wait()
        return await fetch(issuer)

    monkeypatch.setattr(oidc, "_fetch_metadata", _slow)
    first = asyncio.create_task(oidc.check_provider(ISSUER))
    await started.wait()

    await _expect_error(oidc.check_provider(ISSUER), oidc.ERROR_BUSY, "check_running")

    release.set()
    assert (await first)["issuer"] == ISSUER
    # The slot is free again afterwards, also after a failed test.
    assert (await oidc.check_provider(ISSUER))["issuer"] == ISSUER


# --- ID token checks ------------------------------------------------------------------


async def _expect_token_error(provider, reason: str):
    config, flow, query = await _start(provider)
    await _expect_error(
        oidc.complete(config, flow, "code-1", query["state"][0]),
        oidc.ERROR_TOKEN_INVALID,
        reason,
    )


async def test_bad_signature_is_refused(provider, other_signer):
    config, flow, query = await _start(provider)
    provider.id_token = provider.sign(provider.claims(), signer=other_signer)
    await _expect_error(
        oidc.complete(config, flow, "code-1", query["state"][0]),
        oidc.ERROR_TOKEN_INVALID,
        "bad_signature",
    )


async def test_alg_none_is_refused(provider):
    config, flow, query = await _start(provider)
    provider.id_token = jwt.encode(provider.claims(), None, algorithm="none")
    await _expect_error(
        oidc.complete(config, flow, "code-1", query["state"][0]),
        oidc.ERROR_TOKEN_INVALID,
        "algorithm_not_allowed",
    )


async def test_hs256_is_refused(provider):
    config, flow, query = await _start(provider)
    hmac_material = "x" * 32
    provider.id_token = provider.sign(provider.claims(), signer=hmac_material, algorithm="HS256")
    await _expect_error(
        oidc.complete(config, flow, "code-1", query["state"][0]),
        oidc.ERROR_TOKEN_INVALID,
        "algorithm_not_allowed",
    )


async def test_wrong_issuer_is_refused(provider):
    provider.claims_override = {"iss": "https://other.example/"}
    await _expect_token_error(provider, "wrong_issuer")


async def test_wrong_audience_is_refused(provider):
    provider.claims_override = {"aud": "someone-else"}
    await _expect_token_error(provider, "wrong_audience")


async def test_extra_audience_needs_matching_azp(provider):
    provider.claims_override = {"aud": [CLIENT_ID, "someone-else"]}
    await _expect_token_error(provider, "wrong_authorized_party")


async def test_extra_audience_with_azp_is_accepted(provider):
    provider.claims_override = {"aud": [CLIENT_ID, "someone-else"], "azp": CLIENT_ID}
    identity = await _sign_in(provider)
    assert identity.subject == "user-sub-1"


async def test_expired_token_is_refused(provider):
    now = int(time.time())
    provider.claims_override = {"iat": now - 3600, "exp": now - 600}
    await _expect_token_error(provider, "expired")


async def test_token_issued_in_future_is_refused(provider):
    provider.claims_override = {"iat": int(time.time()) + 3600}
    await _expect_token_error(provider, "issued_in_future")


async def test_wrong_nonce_is_refused(provider):
    config, flow, query = await _start(provider)
    provider.nonce = "a-different-nonce"
    await _expect_error(
        oidc.complete(config, flow, "code-1", query["state"][0]),
        oidc.ERROR_TOKEN_INVALID,
        "nonce_mismatch",
    )


async def test_missing_sub_is_refused(provider):
    provider.drop_claims = {"sub"}
    await _expect_token_error(provider, "missing_sub")


async def test_empty_sub_is_refused(provider):
    provider.claims_override = {"sub": "  "}
    await _expect_token_error(provider, "missing_sub")


async def test_oversized_sub_is_refused(provider):
    provider.claims_override = {"sub": "s" * (oidc.SUBJECT_MAX_LENGTH + 1)}
    await _expect_token_error(provider, "sub_too_long")


# --- Signing keys ---------------------------------------------------------------------


async def test_key_rotation_triggers_one_refetch(provider, other_signer):
    await _sign_in(provider)
    assert provider.jwks_fetches == 1

    # The provider rotates to a new key the cached set does not contain.
    provider.signer = other_signer
    provider.kid = "kid-2"
    provider.jwks_entries = [_public_jwk(other_signer, "kid-2")]
    identity = await _sign_in(provider)
    assert identity.subject == "user-sub-1"
    assert provider.jwks_fetches == 2


async def test_token_without_kid_tries_every_key(provider, other_signer):
    # Two signing keys and a token that does not say which. The signer is listed between
    # two others, so neither "first key" nor "last key" alone would verify it.
    provider.jwks_entries = [
        _public_jwk(other_signer, "kid-0"),
        _public_jwk(provider.signer, "kid-1"),
        _public_jwk(_rsa_private(), "kid-2"),
    ]
    config, flow, query = await _start(provider)
    provider.id_token = provider.sign(provider.claims(), kid="")
    identity = await oidc.complete(config, flow, "code-1", query["state"][0])
    assert identity.subject == "user-sub-1"


async def test_token_without_kid_and_no_matching_key_is_refused(provider, other_signer):
    provider.jwks_entries = [_public_jwk(other_signer, "kid-0")]
    config, flow, query = await _start(provider)
    provider.id_token = provider.sign(provider.claims(), kid="")
    await _expect_error(
        oidc.complete(config, flow, "code-1", query["state"][0]),
        oidc.ERROR_TOKEN_INVALID,
        "bad_signature",
    )


async def test_unknown_key_refetch_is_rate_limited(provider, other_signer):
    await _sign_in(provider)
    # A token for a key the provider does not publish: one refetch, then refused.
    provider.signer = other_signer
    provider.kid = "forged"
    await _expect_token_error(provider, "unknown_signing_key")
    assert provider.jwks_fetches == 2
    # A second try straight away does not fetch again.
    await _expect_token_error(provider, "unknown_signing_key")
    assert provider.jwks_fetches == 2


async def test_key_marked_for_another_algorithm_is_not_used(provider):
    provider.jwks_entries[0]["alg"] = "RS512"
    await _expect_token_error(provider, "unknown_signing_key")


# --- Groups and roles -----------------------------------------------------------------


async def test_groups_fall_back_to_userinfo(provider):
    provider.drop_claims = {"groups"}
    provider.userinfo = {"sub": "user-sub-1", "groups": ["gs-admins"]}
    identity = await _sign_in(provider)
    assert identity.groups == ["gs-admins"]
    userinfo_request = provider.requests_to("userinfo_endpoint")[0]
    assert userinfo_request.headers["authorization"] == "Bearer access-1"


async def test_userinfo_for_another_subject_is_refused(provider):
    provider.drop_claims = {"groups"}
    provider.userinfo = {"sub": "someone-else", "groups": ["gs-admins"]}
    await _expect_token_error(provider, "userinfo_sub_mismatch")


async def test_single_group_as_string_is_accepted(provider):
    provider.claims_override = {"groups": "gs-admins"}
    assert (await _sign_in(provider)).groups == ["gs-admins"]


async def test_empty_groups_in_id_token_fall_back_to_userinfo(provider):
    provider.claims_override = {"groups": []}
    provider.userinfo = {"sub": "user-sub-1", "groups": ["gs-operators"]}
    assert (await _sign_in(provider)).groups == ["gs-operators"]


async def test_groups_in_id_token_skip_userinfo(provider):
    await _sign_in(provider)
    assert provider.requests_to("userinfo_endpoint") == []


def test_resolve_role():
    config = _config()
    assert oidc.resolve_role(config, ["gs-admins", "gs-operators"]) == "admin"
    assert oidc.resolve_role(config, ["gs-operators"]) == "operator"
    assert oidc.resolve_role(config, ["other"]) is None
    assert oidc.resolve_role(config, []) is None
    # An unset group name must never match an empty group.
    assert oidc.resolve_role(_config(admin_group="", operator_group=""), [""]) is None
