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

"""Sign-in through one OpenID Connect provider.

This module only talks to the provider: discovery, signing keys, the authorization
redirect, the code exchange and ID token checks. It never touches the database; the
account side lives in `common.auth`.

Nothing secret is ever logged here: no codes, tokens, client secret or PKCE verifier.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote, urlencode, urlsplit

import httpx
import jwt

from common.arguments import arguments

logger = logging.getLogger(__name__)

INTENT_SIGNIN = "signin"
INTENT_LINK = "link"
INTENT_REAUTH = "reauth"
INTENTS = (INTENT_SIGNIN, INTENT_LINK, INTENT_REAUTH)

# Error codes the browser may see. Each maps to one translated message in the UI, so
# provider output and free text never reach the page. `reason` on OidcError is finer
# grained and only goes to logs and tests.
ERROR_DISABLED = "disabled"
ERROR_FLOW_INVALID = "flow_invalid"
ERROR_PROVIDER = "provider_error"
ERROR_TOKEN_INVALID = "token_invalid"
ERROR_NO_ROLE = "no_role"
ERROR_CANCELLED = "cancelled"
# Too many sign-ins waiting on the provider at once; try again in a few minutes.
ERROR_BUSY = "busy"

FLOW_LIFETIME_SECONDS = 600
_max_pending_flows = 1024
# OpenID Connect Core: `sub` is at most 255 ASCII characters.
SUBJECT_MAX_LENGTH = 255
# Per client address, so one client cannot push everyone else's pending sign-ins out.
_max_flows_per_client = 10
_metadata_cache_seconds = 3600
# A failed discovery fetch is remembered this long, so a provider that is down costs one
# outbound request per window instead of one per click on the sign-in button.
_metadata_failure_seconds = 30
# A token naming an unknown key forces a key refetch, but not more often than this,
# so forged key ids cannot make us hammer the provider.
_jwks_forced_refetch_min_seconds = 30
_token_leeway_seconds = 60
_scopes = "openid profile email"

# Asymmetric algorithms only: never `none`, never HS* (an HS* token could be forged by
# anyone who learns the client secret, and some libraries confuse public keys with HMAC keys).
ALLOWED_ALGORITHMS = (
    "RS256",
    "RS384",
    "RS512",
    "PS256",
    "PS384",
    "PS512",
    "ES256",
    "ES384",
    "ES512",
)


class OidcError(Exception):
    def __init__(self, code: str, reason: str):
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class OidcConfig:
    enabled: bool
    issuer: str
    client_id: str
    client_secret: str = ""
    admin_group: str = ""
    operator_group: str = ""


@dataclass(frozen=True)
class OidcIdentity:
    """What a validated sign-in tells us about the person."""

    issuer: str
    subject: str
    groups: List[str]
    preferred_username: Optional[str]
    email: Optional[str]


@dataclass
class PendingFlow:
    """Server-side state for one sign-in redirect, keyed by a random flow id."""

    state: str
    nonce: str
    code_verifier: str
    intent: str
    redirect_uri: str
    # The signed-in user for `link` and `reauth`. The session cookie is SameSite=Strict
    # and does not come back on the provider's redirect, so it is recorded here up front.
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    # The address that started the flow, for the per-client cap.
    client: str = ""
    created_at: float = field(default_factory=time.monotonic)
    # Wall-clock start, compared with the ID token's `auth_time` on reauth.
    started_at: float = field(default_factory=time.time)


def _new_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False)


# Tests replace this to serve a fake provider through httpx.MockTransport.
http_client_factory: Callable[[], httpx.AsyncClient] = _new_http_client

_pending_flows: "OrderedDict[str, PendingFlow]" = OrderedDict()
_metadata_cache: Dict[str, tuple[float, Dict[str, Any]]] = {}
_metadata_failures: Dict[str, tuple[float, "OidcError"]] = {}
_metadata_locks: Dict[str, asyncio.Lock] = {}
_jwks_cache: Dict[str, tuple[float, Dict[str, Any]]] = {}
_jwks_last_forced_refetch: Dict[str, float] = {}


def reset_caches() -> None:
    """Forget pending flows and cached provider data (settings change, tests)."""
    _pending_flows.clear()
    _metadata_cache.clear()
    _metadata_failures.clear()
    _metadata_locks.clear()
    _jwks_cache.clear()
    _jwks_last_forced_refetch.clear()


def current_config() -> OidcConfig:
    """Read the provider settings the admin saved (hot-applied into `arguments`)."""

    def text(key: str) -> str:
        return str(getattr(arguments, key, "") or "").strip()

    return OidcConfig(
        enabled=bool(getattr(arguments, "oidc_enabled", False)),
        issuer=text("oidc_issuer_url"),
        client_id=text("oidc_client_id"),
        client_secret=text("oidc_client_secret"),
        admin_group=text("oidc_admin_group"),
        operator_group=text("oidc_operator_group"),
    )


def redirect_base_url() -> str:
    """The admin's override for this app's public address, or "" to derive it."""
    return str(getattr(arguments, "oidc_redirect_base_url", "") or "").strip().rstrip("/")


def is_configured(config: OidcConfig) -> bool:
    return bool(config.enabled and config.issuer and config.client_id)


def resolve_role(config: OidcConfig, groups: List[str]) -> Optional[str]:
    """Map provider groups to a role. Admin wins when someone is in both groups."""
    group_set = set(groups)
    if config.admin_group and config.admin_group in group_set:
        return "admin"
    if config.operator_group and config.operator_group in group_set:
        return "operator"
    return None


# --- Pending flows -------------------------------------------------------------------


def _refuse_when_full(now: float) -> None:
    """Drop expired flows, then refuse a new sign-in if the store is still full."""
    expired = [
        flow_id
        for flow_id, flow in _pending_flows.items()
        if now - flow.created_at > FLOW_LIFETIME_SECONDS
    ]
    for flow_id in expired:
        del _pending_flows[flow_id]
    # Full overall: refuse the new sign-in rather than evict someone else's.
    if len(_pending_flows) >= _max_pending_flows:
        raise OidcError(ERROR_BUSY, "too_many_pending_flows")


def _make_room(now: float, client: str) -> None:
    """Keep the caps before a new flow is stored."""
    # A client over its own cap loses its own oldest flow, not anyone else's. Behind a
    # reverse proxy this needs the proxy to be trusted (GS_TRUSTED_PROXIES in the Docker
    # image); otherwise every browser arrives with the proxy's address and shares one cap.
    own = [flow_id for flow_id, flow in _pending_flows.items() if flow.client == client]
    for flow_id in own[: max(0, len(own) - _max_flows_per_client + 1)]:
        del _pending_flows[flow_id]
    _refuse_when_full(now)


def pop_flow(flow_id: Optional[str]) -> PendingFlow:
    """Take a pending flow out of the map. A flow can be used once only."""
    if not flow_id:
        raise OidcError(ERROR_FLOW_INVALID, "missing_flow_cookie")
    flow = _pending_flows.pop(flow_id, None)
    if flow is None:
        raise OidcError(ERROR_FLOW_INVALID, "unknown_flow")
    if time.monotonic() - flow.created_at > FLOW_LIFETIME_SECONDS:
        raise OidcError(ERROR_FLOW_INVALID, "expired_flow")
    return flow


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# --- Provider metadata and keys -------------------------------------------------------


async def _get_json(url: str) -> Dict[str, Any]:
    try:
        async with http_client_factory() as client:
            response = await client.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise OidcError(ERROR_PROVIDER, f"unreachable:{type(exc).__name__}") from exc
    if response.status_code != 200:
        raise OidcError(ERROR_PROVIDER, f"http_{response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise OidcError(ERROR_PROVIDER, "invalid_json") from exc
    if not isinstance(payload, dict):
        raise OidcError(ERROR_PROVIDER, "invalid_json")
    return payload


def _require_https(url: Any, name: str) -> str:
    value = str(url or "")
    if not value.startswith("https://") and not _is_local_http(value):
        raise OidcError(ERROR_PROVIDER, f"insecure_{name}")
    return value


def _is_local_http(url: str) -> bool:
    # Plain http is accepted only for a provider on this machine (tests, development).
    parts = urlsplit(url)
    return parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")


def _remembered_metadata(issuer: str) -> Optional[Dict[str, Any]]:
    """The cached discovery document, or None. Raises a failure that is still fresh."""
    now = time.monotonic()
    cached = _metadata_cache.get(issuer)
    if cached and now - cached[0] < _metadata_cache_seconds:
        return cached[1]
    failed = _metadata_failures.get(issuer)
    if failed and now - failed[0] < _metadata_failure_seconds:
        raise OidcError(failed[1].code, failed[1].reason)
    return None


async def get_metadata(issuer: str) -> Dict[str, Any]:
    metadata = _remembered_metadata(issuer)
    if metadata is not None:
        return metadata

    # One fetch per issuer at a time: callers that arrive meanwhile wait for its result
    # instead of each opening their own connection to the provider.
    lock = _metadata_locks.setdefault(issuer, asyncio.Lock())
    async with lock:
        metadata = _remembered_metadata(issuer)
        if metadata is not None:
            return metadata
        try:
            metadata = await _fetch_metadata(issuer)
        except OidcError as exc:
            _metadata_failures[issuer] = (time.monotonic(), exc)
            raise
        _metadata_failures.pop(issuer, None)
        _metadata_cache[issuer] = (time.monotonic(), metadata)
        return metadata


async def _fetch_metadata(issuer: str) -> Dict[str, Any]:
    _require_https(issuer, "issuer")
    metadata = await _get_json(issuer.rstrip("/") + "/.well-known/openid-configuration")
    # The document must describe exactly the issuer we were configured with, or tokens
    # from some other issuer at the same host could be accepted.
    if metadata.get("issuer") != issuer:
        raise OidcError(ERROR_PROVIDER, "discovery_issuer_mismatch")
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        _require_https(metadata.get(key), key)
    if metadata.get("userinfo_endpoint"):
        _require_https(metadata.get("userinfo_endpoint"), "userinfo_endpoint")
    return metadata


_provider_check_running = False


async def check_provider(issuer: str) -> Dict[str, Any]:
    """Read a provider's discovery document and keys the way a sign-in would, for the
    settings screen's connection test. Nothing is cached, so a typo cannot stick.

    Raises OidcError; `reason` says what was wrong.
    """
    global _provider_check_running
    issuer = str(issuer or "").strip()
    if not issuer:
        raise OidcError(ERROR_PROVIDER, "missing_issuer")
    # One at a time: each test is up to two outbound requests with a long timeout.
    if _provider_check_running:
        raise OidcError(ERROR_BUSY, "check_running")
    _provider_check_running = True
    try:
        metadata = await _fetch_metadata(issuer)
        offered = metadata.get("id_token_signing_alg_values_supported")
        algorithms = [alg for alg in offered or [] if alg in ALLOWED_ALGORITHMS]
        # Providers may leave the list out; only a list with nothing usable is a failure.
        if isinstance(offered, list) and not algorithms:
            raise OidcError(ERROR_PROVIDER, "no_supported_algorithm")
        jwks = await _get_json(str(metadata["jwks_uri"]))
        keys = jwks.get("keys")
        if not isinstance(keys, list) or not keys:
            raise OidcError(ERROR_PROVIDER, "invalid_jwks")
        return {"issuer": issuer, "algorithms": algorithms}
    finally:
        _provider_check_running = False


async def _get_jwks(issuer: str, jwks_uri: str, force: bool = False) -> Dict[str, Any]:
    now = time.monotonic()
    cached = _jwks_cache.get(issuer)
    if cached and not force and now - cached[0] < _metadata_cache_seconds:
        return cached[1]
    jwks = await _get_json(jwks_uri)
    if not isinstance(jwks.get("keys"), list):
        raise OidcError(ERROR_PROVIDER, "invalid_jwks")
    _jwks_cache[issuer] = (now, jwks)
    return jwks


def _find_keys(jwks: Dict[str, Any], kid: Optional[str], alg: str) -> List[Any]:
    """Keys that may have signed the token: one if it names a `kid`, else every match."""
    keys: List[Any] = []
    for entry in jwks.get("keys", []):
        if not isinstance(entry, dict):
            continue
        if entry.get("use") not in (None, "sig"):
            continue
        if kid is not None and entry.get("kid") != kid:
            continue
        # A key that names its algorithm may only be used with that algorithm.
        if entry.get("alg") not in (None, alg):
            continue
        try:
            key = jwt.PyJWK(entry, algorithm=alg)
        except (jwt.PyJWKError, jwt.InvalidKeyError):
            # A key of another type (or an unsupported one) cannot verify this token.
            continue
        keys.append(key.key)
    return keys


async def _signing_keys(
    issuer: str, metadata: Dict[str, Any], id_token: str
) -> tuple[List[Any], str]:
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise OidcError(ERROR_TOKEN_INVALID, "malformed_token") from exc

    alg = header.get("alg")
    if alg not in ALLOWED_ALGORITHMS:
        raise OidcError(ERROR_TOKEN_INVALID, "algorithm_not_allowed")
    kid = header.get("kid")

    jwks_uri = str(metadata["jwks_uri"])
    keys = _find_keys(await _get_jwks(issuer, jwks_uri), kid, alg)
    if not keys:
        # Providers rotate keys; refetch once in case this token uses a new one.
        now = time.monotonic()
        last = _jwks_last_forced_refetch.get(issuer, 0.0)
        if now - last >= _jwks_forced_refetch_min_seconds:
            _jwks_last_forced_refetch[issuer] = now
            keys = _find_keys(await _get_jwks(issuer, jwks_uri, force=True), kid, alg)
    if not keys:
        raise OidcError(ERROR_TOKEN_INVALID, "unknown_signing_key")
    return keys, alg


# --- The flow -------------------------------------------------------------------------


async def begin(
    config: OidcConfig,
    intent: str,
    redirect_uri: str,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    client: str = "",
) -> tuple[str, str]:
    """Start a sign-in. Returns (flow id for the cookie, provider URL to send the browser to)."""
    if not is_configured(config):
        raise OidcError(ERROR_DISABLED, "not_configured")
    if intent not in INTENTS:
        raise OidcError(ERROR_FLOW_INVALID, "unknown_intent")

    # Checked before the provider is asked, so a full store costs no outbound request.
    _refuse_when_full(time.monotonic())
    metadata = await get_metadata(config.issuer)

    flow = PendingFlow(
        state=secrets.token_urlsafe(32),
        nonce=secrets.token_urlsafe(32),
        code_verifier=secrets.token_urlsafe(64),
        intent=intent,
        redirect_uri=redirect_uri,
        user_id=user_id,
        session_id=session_id,
        client=client,
    )
    flow_id = secrets.token_urlsafe(32)
    _make_room(flow.created_at, client)
    _pending_flows[flow_id] = flow

    params = {
        "response_type": "code",
        "client_id": config.client_id,
        "redirect_uri": redirect_uri,
        "scope": _scopes,
        "state": flow.state,
        "nonce": flow.nonce,
        "code_challenge": _pkce_challenge(flow.code_verifier),
        "code_challenge_method": "S256",
    }
    if intent == INTENT_REAUTH:
        # Ask the provider for a fresh login rather than a silent single sign-on.
        # max_age=0 also obliges it to report `auth_time`, which complete() checks.
        params["prompt"] = "login"
        params["max_age"] = "0"
    endpoint = str(metadata["authorization_endpoint"])
    separator = "&" if "?" in endpoint else "?"
    return flow_id, f"{endpoint}{separator}{urlencode(params)}"


def check_state(flow: PendingFlow, returned_state: Optional[str]) -> None:
    # Constant-time compare so the state cannot be guessed byte by byte.
    if not returned_state or not hmac.compare_digest(flow.state, str(returned_state)):
        raise OidcError(ERROR_FLOW_INVALID, "state_mismatch")


def _client_auth(
    config: OidcConfig, metadata: Dict[str, Any]
) -> tuple[Dict[str, str], Dict[str, str]]:
    """Return (extra form fields, extra headers) that authenticate us at the token endpoint."""
    if not config.client_secret:
        # Public client: PKCE alone proves this is the browser that started the flow.
        return {"client_id": config.client_id}, {}
    methods = metadata.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    if "client_secret_basic" in methods:
        # RFC 6749 2.3.1: both parts are form-encoded before base64.
        raw = f"{quote(config.client_id, safe='')}:{quote(config.client_secret, safe='')}"
        encoded = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        return {}, {"Authorization": f"Basic {encoded}"}
    return {"client_id": config.client_id, "client_secret": config.client_secret}, {}


async def _exchange_code(
    config: OidcConfig, metadata: Dict[str, Any], flow: PendingFlow, code: str
) -> Dict[str, Any]:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": flow.redirect_uri,
        "code_verifier": flow.code_verifier,
    }
    extra_form, headers = _client_auth(config, metadata)
    form.update(extra_form)
    headers["Accept"] = "application/json"
    try:
        async with http_client_factory() as client:
            response = await client.post(
                str(metadata["token_endpoint"]), data=form, headers=headers
            )
    except httpx.HTTPError as exc:
        raise OidcError(ERROR_PROVIDER, f"unreachable:{type(exc).__name__}") from exc
    if response.status_code != 200:
        raise OidcError(ERROR_PROVIDER, f"token_endpoint_http_{response.status_code}")
    try:
        tokens = response.json()
    except ValueError as exc:
        raise OidcError(ERROR_PROVIDER, "token_endpoint_invalid_json") from exc
    if not isinstance(tokens, dict) or not isinstance(tokens.get("id_token"), str):
        raise OidcError(ERROR_PROVIDER, "no_id_token")
    return tokens


def _decode(config: OidcConfig, id_token: str, keys: List[Any], alg: str) -> Dict[str, Any]:
    # Without a `kid` several keys can match: a bad signature means try the next one.
    for key in keys[:-1]:
        try:
            return _decode_with(config, id_token, key, alg)
        except jwt.InvalidSignatureError:
            continue
    return _decode_with(config, id_token, keys[-1], alg)


def _decode_with(config: OidcConfig, id_token: str, key: Any, alg: str) -> Dict[str, Any]:
    claims: Dict[str, Any] = jwt.decode(
        id_token,
        key=key,
        algorithms=[alg],
        audience=config.client_id,
        issuer=config.issuer,
        leeway=_token_leeway_seconds,
        options={"require": ["exp", "iat", "iss", "aud", "sub"]},
    )
    return claims


async def validate_id_token(
    config: OidcConfig,
    metadata: Dict[str, Any],
    id_token: str,
    nonce: str,
    authenticated_since: Optional[float] = None,
) -> Dict[str, Any]:
    """Check the ID token. With `authenticated_since` (reauth), the provider must have
    signed the person in at or after that time, as its `auth_time` claim states."""
    keys, alg = await _signing_keys(config.issuer, metadata, id_token)
    try:
        claims = _decode(config, id_token, keys, alg)
    except jwt.InvalidSignatureError as exc:
        raise OidcError(ERROR_TOKEN_INVALID, "bad_signature") from exc
    except jwt.ExpiredSignatureError as exc:
        raise OidcError(ERROR_TOKEN_INVALID, "expired") from exc
    except jwt.InvalidIssuerError as exc:
        raise OidcError(ERROR_TOKEN_INVALID, "wrong_issuer") from exc
    except jwt.InvalidAudienceError as exc:
        raise OidcError(ERROR_TOKEN_INVALID, "wrong_audience") from exc
    except jwt.ImmatureSignatureError as exc:
        raise OidcError(ERROR_TOKEN_INVALID, "issued_in_future") from exc
    except jwt.MissingRequiredClaimError as exc:
        raise OidcError(ERROR_TOKEN_INVALID, f"missing_{exc.claim}") from exc
    except jwt.PyJWTError as exc:
        raise OidcError(ERROR_TOKEN_INVALID, "invalid_token") from exc

    # With several audiences, OIDC requires `azp` to name us; if present it must match.
    audiences = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
    azp = claims.get("azp")
    if (len(audiences) > 1 or azp is not None) and azp != config.client_id:
        raise OidcError(ERROR_TOKEN_INVALID, "wrong_authorized_party")

    if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], nonce):
        raise OidcError(ERROR_TOKEN_INVALID, "nonce_mismatch")
    if not isinstance(claims.get("sub"), str) or not claims["sub"].strip():
        raise OidcError(ERROR_TOKEN_INVALID, "missing_sub")
    if len(claims["sub"]) > SUBJECT_MAX_LENGTH:
        # SQLite does not enforce the column length, so refuse an oversized value here.
        raise OidcError(ERROR_TOKEN_INVALID, "sub_too_long")
    if authenticated_since is not None:
        # A provider that ignored prompt=login would hand back an old login here.
        auth_time = claims.get("auth_time")
        if isinstance(auth_time, bool) or not isinstance(auth_time, (int, float)):
            raise OidcError(ERROR_TOKEN_INVALID, "missing_auth_time")
        if auth_time < authenticated_since - _token_leeway_seconds:
            raise OidcError(ERROR_TOKEN_INVALID, "stale_auth_time")
    return claims


def _groups_from(claims: Dict[str, Any]) -> Optional[List[str]]:
    """Group names from a `groups` claim, or None when it says nothing (absent or empty)."""
    groups = claims.get("groups")
    if isinstance(groups, str):
        # Some providers send a single group as a plain string.
        groups = [groups]
    if not isinstance(groups, list):
        return None
    names = [str(group) for group in groups if isinstance(group, (str, int))]
    return names or None


async def _fetch_userinfo(metadata: Dict[str, Any], access_token: str) -> Dict[str, Any]:
    try:
        async with http_client_factory() as client:
            response = await client.get(
                str(metadata["userinfo_endpoint"]),
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
    except httpx.HTTPError as exc:
        raise OidcError(ERROR_PROVIDER, f"unreachable:{type(exc).__name__}") from exc
    if response.status_code != 200:
        raise OidcError(ERROR_PROVIDER, f"userinfo_http_{response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        # A signed (JWT) userinfo response is not supported; groups belong in JSON here.
        raise OidcError(ERROR_PROVIDER, "userinfo_not_json") from exc
    if not isinstance(payload, dict):
        raise OidcError(ERROR_PROVIDER, "userinfo_not_json")
    return payload


async def complete(
    config: OidcConfig, flow: PendingFlow, code: Optional[str], returned_state: Optional[str]
) -> OidcIdentity:
    """Finish a sign-in: check state, exchange the code, validate the ID token."""
    if not is_configured(config):
        raise OidcError(ERROR_DISABLED, "not_configured")
    check_state(flow, returned_state)
    if not code:
        raise OidcError(ERROR_PROVIDER, "missing_code")

    metadata = await get_metadata(config.issuer)
    tokens = await _exchange_code(config, metadata, flow, str(code))
    claims = await validate_id_token(
        config,
        metadata,
        tokens["id_token"],
        flow.nonce,
        authenticated_since=flow.started_at if flow.intent == INTENT_REAUTH else None,
    )

    groups = _groups_from(claims)
    if groups is None and metadata.get("userinfo_endpoint") and tokens.get("access_token"):
        # Some providers put groups only at the userinfo endpoint, not in the ID token.
        userinfo = await _fetch_userinfo(metadata, str(tokens["access_token"]))
        # OIDC Core 5.3.2: userinfo must describe the same person as the ID token.
        if userinfo.get("sub") != claims["sub"]:
            raise OidcError(ERROR_TOKEN_INVALID, "userinfo_sub_mismatch")
        groups = _groups_from(userinfo)

    preferred_username = claims.get("preferred_username")
    email = claims.get("email")
    return OidcIdentity(
        issuer=config.issuer,
        subject=claims["sub"],
        groups=groups or [],
        preferred_username=preferred_username if isinstance(preferred_username, str) else None,
        email=email if isinstance(email, str) else None,
    )
