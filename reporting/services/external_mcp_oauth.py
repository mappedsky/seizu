"""Seizu as each user's MCP OAuth client for ``user_oauth`` gateways (AGT-059, AGT-060).

A user connects a gateway once from Chat Connections:

1. ``begin_connect`` follows the gateway's 401 to its protected-resource
   metadata (RFC 9728) and authorization-server metadata (RFC 8414).
2. It finds or registers Seizu's client, and returns the authorization URL plus
   an encrypted cookie holding the state, the PKCE verifier and the user.
3. ``complete_connect`` accepts the authorization response only from the
   browser carrying that cookie and only from the expected issuer (RFC 9207),
   exchanges the code, and stores the grant in the token vault.

From then on ``access_token`` returns that user's current access token. A
refresh runs under the vault's refresh claim, so at most one process spends a
grant's refresh token at a time, and writes back conditionally on the revision
it read.

Metadata and client-registration shapes, discovery URL order and PKCE come from
the MCP SDK (``mcp.shared.auth``, ``mcp.client.auth``). Its request flow is not
used: it replays a request after authorizing, which AGT-059 forbids, and has no
browser binding. Nothing here imports ``external_mcp``; failures are this
module's exceptions, which ``external_mcp`` maps to connection statuses.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import functools
import hmac
import json
import logging
import os
import secrets
import ssl
import time
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx2
from mcp.client.auth import OAuthRegistrationError, PKCEParameters
from mcp.client.auth.oauth2 import check_registration_usable
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_field_from_www_auth,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken, ProtectedResourceMetadata
from pydantic import BaseModel, ValidationError

from reporting import settings
from reporting.authnz import CurrentUser
from reporting.schema.external_mcp import ExternalMCPAuthMode, ExternalMCPProxy
from reporting.services import encryption, token_vault
from reporting.services.token_vault import ClientRegistration, DelegatedGrant, StoredGrant

logger = logging.getLogger(__name__)

CONNECT_COOKIE_NAME = "seizu_mcp_connect"
CONNECT_COOKIE_MAX_AGE_SECONDS = 10 * 60
CALLBACK_PATH = "/api/v1/chat/connections/oauth/callback"
_CONNECT_AAD = b"seizu-mcp-connect-v1"
# An access token this close to its expiry is refreshed before use.
_REFRESH_MARGIN_SECONDS = 60
_PROBE_PROTOCOL_VERSION = "2025-11-25"
_HTTP_TIMEOUT_SECONDS = 20.0
# Bounds the whole refresh, so a claim (lease below) always outlives its holder's
# work; the gap absorbs clock skew between processes.
_REFRESH_DEADLINE_SECONDS = 45
_REFRESH_LEASE_SECONDS = 60
_REFRESH_WAIT_SECONDS = _REFRESH_LEASE_SECONDS + 10
_REFRESH_POLL_SECONDS = 0.25
# How many times one refresh may rewrite its rotation after a cleared access
# token moved the revision, before giving up rather than chasing it.
_REFRESH_ATTEMPTS = 3
_MAX_RESPONSE_BYTES = 256 * 1024


class OAuthConnectError(RuntimeError):
    """Connecting failed. ``code`` is a stable, display-safe reason for the redirect back."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class GrantUnavailable(RuntimeError):
    """The user has no usable grant: never connected, revoked, or unreadable."""


class GatewayOAuthUnavailable(RuntimeError):
    """The gateway's authorization server could not be reached or answered unexpectedly."""


@dataclass(frozen=True)
class ServerMetadata:
    resource: str
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str | None = None
    revocation_endpoint: str | None = None
    token_endpoint_auth_methods: tuple[str, ...] | None = None
    # RFC 9207: the server promises an ``iss`` on every authorization response.
    issues_authorization_response_iss: bool = False


@dataclass(frozen=True)
class ConnectStart:
    authorization_url: str
    cookie: str


@dataclass(frozen=True)
class ConnectResult:
    proxy_name: str
    user_id: str
    #: The page that started the connection, as sealed at begin_connect.
    return_to: str | None = None


# ── transport ───────────────────────────────────────────────────────────────


@functools.lru_cache(maxsize=4)
def _ssl_context_for(ca_file: str) -> ssl.SSLContext:
    context = httpx2.create_ssl_context()
    if not ca_file:
        return context
    try:
        context.load_verify_locations(cafile=ca_file)
    except (OSError, ssl.SSLError) as exc:
        raise RuntimeError(f"MCP_EXTERNAL_CA_FILE could not be loaded from {ca_file!r}") from exc
    return context


def ssl_verification() -> ssl.SSLContext:
    """TLS verification for external MCP traffic: the system store plus ``MCP_EXTERNAL_CA_FILE``.

    One context per process, since building one blocks the event loop. It holds
    trust roots only, never a user's identity.
    """
    return _ssl_context_for(settings.MCP_EXTERNAL_CA_FILE)


@asynccontextmanager
async def _http_client(proxy: ExternalMCPProxy) -> AsyncIterator[httpx2.AsyncClient]:
    async with httpx2.AsyncClient(
        verify=ssl_verification(),
        timeout=httpx2.Timeout(min(_HTTP_TIMEOUT_SECONDS, proxy.connect_timeout_seconds * 2)),
        follow_redirects=False,
    ) as client:
        yield client


async def _read_json(response: httpx2.Response, what: str) -> Any:
    """Read a response body as JSON, refusing one over the size limit before buffering it."""
    declared = response.headers.get("Content-Length", "")
    if declared.isdigit() and int(declared) > _MAX_RESPONSE_BYTES:
        raise GatewayOAuthUnavailable(f"{what} is too large")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > _MAX_RESPONSE_BYTES:
            raise GatewayOAuthUnavailable(f"{what} is too large")
    try:
        return json.loads(body)
    except ValueError as exc:
        raise GatewayOAuthUnavailable(f"{what} is not JSON") from exc


async def _request_json(client: httpx2.AsyncClient, method: str, url: str, what: str, **kwargs: Any) -> tuple[int, Any]:
    """Send a request and return its status and JSON body.

    A success's body must be JSON. A 400 or 401 body is read for its OAuth error
    and is None when it is not JSON. Any other status's body is never read.
    """
    headers = {"Accept": "application/json", **kwargs.pop("headers", {})}
    try:
        async with client.stream(method, url, headers=headers, **kwargs) as response:
            status = response.status_code
            if status in (200, 201):
                return status, await _read_json(response, what)
            if status in (400, 401):
                try:
                    return status, await _read_json(response, what)
                except GatewayOAuthUnavailable:
                    return status, None
            return status, None
    except httpx2.HTTPError as exc:
        raise GatewayOAuthUnavailable(f"{what} could not be reached") from exc


def _parse[ModelT: BaseModel](model: type[ModelT], data: Any, what: str) -> ModelT:
    if not isinstance(data, dict):
        raise GatewayOAuthUnavailable(f"{what} is not a JSON object")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise GatewayOAuthUnavailable(f"{what} is malformed") from exc


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, (parts.hostname or "").lower(), port


def _optional_url(value: Any) -> str | None:
    return str(value) if value is not None else None


# ── discovery ───────────────────────────────────────────────────────────────


def _configured_issuer(proxy: ExternalMCPProxy) -> str | None:
    """The authorization server a pre-registered client belongs to; None for dynamic registration."""
    if proxy.oauth is None or not proxy.oauth.client_id:
        return None
    return proxy.oauth.issuer


async def discover(proxy: ExternalMCPProxy) -> ServerMetadata:
    """Find the authorization server for ``proxy`` from an unauthenticated request."""
    async with _http_client(proxy) as client:
        try:
            async with client.stream(
                "POST",
                proxy.url,
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                headers={
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": _PROBE_PROTOCOL_VERSION,
                },
            ) as probe:
                # Only the challenge header matters; the body is never read.
                challenged = extract_field_from_www_auth(probe, "resource_metadata")
        except httpx2.HTTPError as exc:
            raise GatewayOAuthUnavailable("the gateway could not be reached") from exc
        resource_data: dict[str, Any] | None = None
        for url in build_protected_resource_metadata_discovery_urls(challenged, proxy.url):
            if _origin(url) != _origin(proxy.url):
                raise GatewayOAuthUnavailable("the protected-resource metadata is on another origin")
            status, data = await _request_json(client, "GET", url, "the protected-resource metadata")
            if status == 200 and isinstance(data, dict):
                resource_data = data
                break
        if resource_data is None:
            raise GatewayOAuthUnavailable("the gateway publishes no protected-resource metadata")
        _parse(ProtectedResourceMetadata, resource_data, "the protected-resource metadata")
        # Identifiers are compared as the server wrote them (RFC 8414 section
        # 3.3), never as a URL parser renders them.
        resource = str(resource_data["resource"])
        if _origin(resource) != _origin(proxy.url):
            raise GatewayOAuthUnavailable("the protected resource is not the configured gateway")
        advertised = [str(server) for server in resource_data["authorization_servers"]]
        expected = _configured_issuer(proxy)
        if expected is None:
            issuer = advertised[0]
        elif expected in advertised:
            issuer = expected
        else:
            # A pre-registered client's credentials go only to its own server.
            raise OAuthConnectError(
                "issuer_mismatch", f"the gateway for {proxy.name!r} does not name the configured oauth.issuer"
            )
        return await _authorization_server(client, issuer, resource)


async def _authorization_server(client: httpx2.AsyncClient, issuer: str, resource: str) -> ServerMetadata:
    for url in build_oauth_authorization_server_metadata_discovery_urls(issuer, resource):
        status, data = await _request_json(client, "GET", url, "the authorization-server metadata")
        if status != 200 or not isinstance(data, dict):
            continue
        # RFC 8414 section 3.3: metadata naming another issuer must not be used.
        if data.get("issuer") != issuer:
            raise GatewayOAuthUnavailable("the authorization-server metadata names a different issuer")
        metadata = _parse(OAuthMetadata, data, "the authorization-server metadata")
        # MCP authorization: without advertised S256 support the client must not proceed.
        if "S256" not in (metadata.code_challenge_methods_supported or []):
            raise GatewayOAuthUnavailable("the authorization server does not support PKCE S256")
        methods = metadata.token_endpoint_auth_methods_supported
        return ServerMetadata(
            resource=resource,
            issuer=issuer,
            authorization_endpoint=str(data["authorization_endpoint"]),
            token_endpoint=str(data["token_endpoint"]),
            registration_endpoint=_optional_url(data.get("registration_endpoint")),
            revocation_endpoint=_optional_url(data.get("revocation_endpoint")),
            token_endpoint_auth_methods=tuple(methods) if methods is not None else None,
            issues_authorization_response_iss=bool(metadata.authorization_response_iss_parameter_supported),
        )
    raise GatewayOAuthUnavailable("the authorization server publishes no metadata")


# ── client registration ─────────────────────────────────────────────────────


def _configured_client(proxy: ExternalMCPProxy, redirect_uri: str) -> ClientRegistration | None:
    config = proxy.oauth
    if config is None or not config.client_id:
        return None
    if not config.client_secret_env:
        return ClientRegistration(
            client_id=config.client_id, redirect_uri=redirect_uri, token_endpoint_auth_method="none"
        )
    secret = os.environ.get(config.client_secret_env, "").strip()
    if not secret:
        raise OAuthConnectError("client_misconfigured", f"{config.client_secret_env} is empty for proxy {proxy.name!r}")
    return ClientRegistration(
        client_id=config.client_id,
        redirect_uri=redirect_uri,
        client_secret=secret,
        token_endpoint_auth_method=config.token_endpoint_auth_method,
    )


def _registration_auth_method(server: ServerMetadata) -> str:
    """Prefer a confidential client the server says it can authenticate; a public one otherwise."""
    supported = server.token_endpoint_auth_methods
    if supported is None or "client_secret_basic" in supported:
        return "client_secret_basic"
    if "client_secret_post" in supported:
        return "client_secret_post"
    if "none" in supported:
        return "none"
    raise OAuthConnectError("registration_unsupported", "the gateway supports no client authentication Seizu has")


async def _client_for_connect(
    client: httpx2.AsyncClient, proxy: ExternalMCPProxy, server: ServerMetadata, redirect_uri: str
) -> ClientRegistration:
    configured = _configured_client(proxy, redirect_uri)
    if configured is not None:
        return configured
    try:
        existing = await token_vault.find_client(server.issuer, redirect_uri)
    except token_vault.VaultError:
        # Unreadable (its key was removed): register afresh rather than refuse
        # every connection. Grants issued to the old client fail on their own.
        existing = None
    if existing is not None:
        return existing
    if not server.registration_endpoint:
        raise OAuthConnectError(
            "registration_unsupported",
            f"the gateway for {proxy.name!r} does not support dynamic registration; configure oauth.client_id",
        )
    body: dict[str, Any] = {
        "client_name": "Seizu",
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": _registration_auth_method(server),
    }
    if proxy.oauth and proxy.oauth.scope:
        body["scope"] = proxy.oauth.scope
    status, data = await _request_json(
        client, "POST", server.registration_endpoint, "the client registration", json=body
    )
    if status not in (200, 201):
        raise OAuthConnectError("registration_refused", f"the gateway refused client registration ({status})")
    if isinstance(data, dict):
        # Credentials are bound to the server Seizu registered with, not to one
        # the response claims.
        data.pop("issuer", None)
    info = _parse(OAuthClientInformationFull, data, "the client registration")
    try:
        check_registration_usable(info)
    except OAuthRegistrationError as exc:
        raise OAuthConnectError("registration_unsupported", str(exc)) from exc
    registration = ClientRegistration(
        client_id=info.client_id,
        redirect_uri=redirect_uri,
        client_secret=info.client_secret or None,
        token_endpoint_auth_method=info.token_endpoint_auth_method
        or ("client_secret_basic" if info.client_secret else "none"),
    )
    await token_vault.save_client(server.issuer, registration)
    return registration


async def _client_for_grant(proxy: ExternalMCPProxy, grant: DelegatedGrant) -> ClientRegistration:
    configured = _configured_client(proxy, redirect_uri="")
    if configured is not None:
        if configured.client_id != grant.client_id or grant.issuer != _configured_issuer(proxy):
            raise GrantUnavailable("the grant was issued to a client that is no longer configured")
        return configured
    if not grant.issuer:
        raise GrantUnavailable("the grant does not name its authorization server")
    try:
        registration = await token_vault.load_client(grant.issuer, grant.client_id)
    except token_vault.VaultError as exc:
        raise GrantUnavailable("the client registration cannot be read") from exc
    if registration is None:
        raise GrantUnavailable("the client registration is gone")
    return registration


# ── token endpoint ──────────────────────────────────────────────────────────


def _authenticate_client(
    proxy: ExternalMCPProxy, registration: ClientRegistration, form: dict[str, str], headers: dict[str, str]
) -> None:
    """Add the client's credentials to a token or revocation request, as it was registered."""
    method = registration.token_endpoint_auth_method
    if method == "client_secret_basic" and registration.client_secret:
        client_id, secret = registration.client_id, registration.client_secret
        if proxy.oauth is None or proxy.oauth.client_secret_basic_encoding == "form_urlencoded":
            # RFC 6749 section 2.3.1: each value is form-encoded before Basic.
            client_id, secret = quote(client_id, safe=""), quote(secret, safe="")
        pair = f"{client_id}:{secret}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode("ascii")
        return
    form["client_id"] = registration.client_id
    if method == "client_secret_post" and registration.client_secret:
        form["client_secret"] = registration.client_secret


async def _token_request(
    client: httpx2.AsyncClient,
    proxy: ExternalMCPProxy,
    token_endpoint: str,
    registration: ClientRegistration,
    fields: dict[str, str],
) -> OAuthToken:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    form = dict(fields)
    _authenticate_client(proxy, registration, form, headers)
    status, data = await _request_json(
        client, "POST", token_endpoint, "the token response", content=urlencode(form), headers=headers
    )
    if status in (400, 401):
        error = data.get("error") if isinstance(data, dict) else None
        if error in {"invalid_grant", "invalid_client", "unauthorized_client"}:
            raise GrantUnavailable(f"the authorization server refused the grant ({error})")
        raise GatewayOAuthUnavailable(f"the token endpoint refused the request ({status})")
    if status != 200:
        raise GatewayOAuthUnavailable(f"the token endpoint failed ({status})")
    tokens = _parse(OAuthToken, data, "the token response")
    if not tokens.access_token:
        raise GatewayOAuthUnavailable("the token response has no access token")
    return tokens


def _expires_at(tokens: OAuthToken) -> int | None:
    if tokens.expires_in is None:
        return None
    return int(time.time()) + max(0, tokens.expires_in)


# ── connecting ──────────────────────────────────────────────────────────────


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


async def begin_connect(
    proxy: ExternalMCPProxy, user: CurrentUser, redirect_uri: str, *, return_to: str | None = None
) -> ConnectStart:
    """Return where to send the browser, and the cookie that must come back with it.

    ``redirect_uri`` must be the configured, trusted callback address, never one
    derived from the request: it is registered with the gateway and receives the
    authorization code. ``return_to`` is an already-validated same-origin path
    the callback sends the browser back to; it travels sealed in the cookie, so
    the callback never takes a destination from its own query string.
    """
    if proxy.auth_mode != ExternalMCPAuthMode.USER_OAUTH or not proxy.enabled:
        raise OAuthConnectError("not_connectable", f"proxy {proxy.name!r} is not a user_oauth gateway")
    server = await discover(proxy)
    async with _http_client(proxy) as client:
        registration = await _client_for_connect(client, proxy, server, redirect_uri)
    pkce = PKCEParameters.generate()
    state = secrets.token_urlsafe(32)
    params = {
        "response_type": "code",
        "client_id": registration.client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": pkce.code_challenge,
        "code_challenge_method": "S256",
        "state": state,
        "resource": server.resource,
    }
    if proxy.oauth and proxy.oauth.scope:
        params["scope"] = proxy.oauth.scope
    separator = "&" if urlsplit(server.authorization_endpoint).query else "?"
    payload = {
        "state": state,
        "verifier": pkce.code_verifier,
        "user_id": user.user.user_id,
        "proxy": proxy.name,
        "proxy_url": proxy.url,
        "resource": server.resource,
        "issuer": server.issuer,
        "iss_required": server.issues_authorization_response_iss,
        "token_endpoint": server.token_endpoint,
        "revocation_endpoint": server.revocation_endpoint,
        "client_id": registration.client_id,
        "redirect_uri": redirect_uri,
        "exp": int(time.time()) + CONNECT_COOKIE_MAX_AGE_SECONDS,
    }
    if return_to:
        payload["return_to"] = return_to
    sealed = await encryption.session_cipher().encrypt(
        json.dumps(payload, separators=(",", ":")).encode(), _CONNECT_AAD
    )
    return ConnectStart(
        authorization_url=server.authorization_endpoint + separator + urlencode(params), cookie=_b64url(sealed)
    )


async def _open_connect_cookie(cookie: str | None) -> dict[str, Any]:
    if not cookie:
        raise OAuthConnectError("connect_expired", "no connection is in progress in this browser")
    try:
        plaintext = await encryption.session_cipher().decrypt(_b64url_decode(cookie), _CONNECT_AAD)
        payload = json.loads(plaintext)
    except (ValueError, encryption.DecryptionError) as exc:
        raise OAuthConnectError("connect_expired", "the connection cookie is invalid") from exc
    if not isinstance(payload, dict) or int(payload.get("exp", 0)) <= time.time():
        raise OAuthConnectError("connect_expired", "the connection attempt expired")
    return payload


def _check_response_issuer(payload: dict[str, Any], iss: str | None) -> None:
    """RFC 9207: the response must come from the server the request went to."""
    if iss is not None:
        if iss != payload.get("issuer"):
            raise OAuthConnectError("issuer_mismatch", "the authorization response came from another issuer")
    elif payload.get("iss_required"):
        raise OAuthConnectError("issuer_mismatch", "the authorization response does not name its issuer")


async def complete_connect(
    cookie: str | None, *, state: str, code: str, iss: str | None, proxies: list[ExternalMCPProxy]
) -> ConnectResult:
    """Exchange the authorization code for the user who started this browser's connection."""
    payload = await _open_connect_cookie(cookie)
    if not state or not hmac.compare_digest(str(payload.get("state", "")), state):
        raise OAuthConnectError("state_mismatch", "the authorization response does not match this connection")
    _check_response_issuer(payload, iss)
    proxy = next(
        (
            p
            for p in proxies
            if p.name == payload.get("proxy")
            and p.enabled
            and p.auth_mode == ExternalMCPAuthMode.USER_OAUTH
            and p.url == payload.get("proxy_url")
        ),
        None,
    )
    if proxy is None:
        raise OAuthConnectError("not_connectable", "the gateway is no longer configured")
    issuer = str(payload["issuer"])
    client_id = str(payload["client_id"])
    redirect_uri = str(payload["redirect_uri"])
    registration = _configured_client(proxy, redirect_uri)
    if registration is not None and _configured_issuer(proxy) != issuer:
        raise OAuthConnectError("issuer_mismatch", "the configured client belongs to another issuer")
    if registration is None:
        registration = await token_vault.load_client(issuer, client_id)
    if registration is None or registration.client_id != client_id:
        raise OAuthConnectError("client_missing", "Seizu's client registration with the gateway is gone")
    async with _http_client(proxy) as client:
        try:
            tokens = await _token_request(
                client,
                proxy,
                str(payload["token_endpoint"]),
                registration,
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": str(payload["verifier"]),
                    "resource": str(payload["resource"]),
                },
            )
        except GrantUnavailable as exc:
            raise OAuthConnectError("code_rejected", "the gateway rejected the authorization") from exc
    if not tokens.refresh_token:
        raise OAuthConnectError("no_refresh_token", "the gateway did not grant offline access")
    grant = DelegatedGrant(
        refresh_token=tokens.refresh_token,
        token_endpoint=str(payload["token_endpoint"]),
        client_id=client_id,
        access_token=tokens.access_token,
        access_token_expires_at=_expires_at(tokens),
        scope=tokens.scope,
        issuer=issuer,
        revocation_endpoint=payload.get("revocation_endpoint"),
        resource=str(payload["resource"]),
    )
    user_id = str(payload["user_id"])
    await token_vault.save(user_id, proxy.name, proxy.url, grant)
    return_to = payload.get("return_to")
    return ConnectResult(
        proxy_name=proxy.name, user_id=user_id, return_to=return_to if isinstance(return_to, str) else None
    )


# ── using a grant ───────────────────────────────────────────────────────────

# Serializes this process's own callers before they contend for the vault's
# cross-process refresh claim.
_refresh_locks: weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock] = weakref.WeakValueDictionary()


def _fresh(grant: DelegatedGrant) -> bool:
    if not grant.access_token:
        return False
    return (
        grant.access_token_expires_at is None or grant.access_token_expires_at - _REFRESH_MARGIN_SECONDS > time.time()
    )


async def _load(proxy: ExternalMCPProxy, user: CurrentUser) -> StoredGrant:
    try:
        stored = await token_vault.load(user.user.user_id, proxy.name, proxy.url)
    except token_vault.VaultError as exc:
        raise GrantUnavailable("the stored grant cannot be read") from exc
    if stored is None:
        raise GrantUnavailable("the user has not connected this gateway")
    return stored


async def access_token(proxy: ExternalMCPProxy, user: CurrentUser) -> str:
    """Return the user's access token for ``proxy``, refreshing it first if it is about to expire.

    The vault's key service being unreachable is ``GatewayOAuthUnavailable``,
    a transient failure, never ``GrantUnavailable``: the grant is intact.
    """
    key = (user.user.user_id, proxy.name)
    lock = _refresh_locks.get(key)
    if lock is None:
        lock = _refresh_locks[key] = asyncio.Lock()
    async with lock:
        try:
            stored = await _load(proxy, user)
            if _fresh(stored.grant):
                return str(stored.grant.access_token)
            return await _refresh_under_claim(proxy, user)
        except encryption.CipherUnavailable as exc:
            raise GatewayOAuthUnavailable("the token vault's key service is unavailable") from exc


async def _refresh_under_claim(proxy: ExternalMCPProxy, user: CurrentUser) -> str:
    """Refresh while holding the grant's claim, or wait for whoever holds it to finish."""
    user_id = user.user.user_id
    deadline = time.monotonic() + _REFRESH_WAIT_SECONDS
    while True:
        claim = await token_vault.claim_refresh(user_id, proxy.name, proxy.url, lease_seconds=_REFRESH_LEASE_SECONDS)
        if claim is not None:
            try:
                # Whoever held the claim before may have refreshed already.
                stored = await _load(proxy, user)
                if _fresh(stored.grant):
                    return str(stored.grant.access_token)
                try:
                    async with asyncio.timeout(_REFRESH_DEADLINE_SECONDS):
                        return await _refresh(proxy, user, stored)
                except TimeoutError as exc:
                    raise GatewayOAuthUnavailable("refreshing the grant timed out") from exc
            except _GrantReplaced:
                # This claim was on the grant that was replaced; the replacement
                # is refreshed only under a claim of its own, taken next pass.
                if time.monotonic() >= deadline:
                    raise GatewayOAuthUnavailable("the grant kept changing while it was being refreshed") from None
                continue
            finally:
                await token_vault.release_refresh(user_id, proxy.name, proxy.url, claim)
        stored = await _load(proxy, user)
        if _fresh(stored.grant):
            return str(stored.grant.access_token)
        if time.monotonic() >= deadline:
            raise GatewayOAuthUnavailable("another process is still refreshing this grant")
        await asyncio.sleep(_REFRESH_POLL_SECONDS)


class _GrantReplaced(Exception):
    """A reconnect replaced the grant mid-refresh, and the replacement's access token is not fresh."""


async def _refresh(proxy: ExternalMCPProxy, user: CurrentUser, stored: StoredGrant) -> str:
    """Refresh the stored grant and return an access token from the grant the vault holds afterwards.

    Callers hold the grant's refresh claim, so the only writers that can move
    the revision meanwhile are outside it: a reconnect, a disconnect, or a 401
    clearing the access token. A refused write is therefore authoritative.
    The token just obtained is returned only once it is stored; otherwise the
    current grant decides: none means disconnected and fails closed, a
    different refresh token means a reconnect, and the same refresh token
    means only the access token was cleared, so the rotation is written again
    rather than lost. A reconnected grant is never refreshed here: a
    disconnect deletes the row this claim was on, so ``_GrantReplaced`` sends
    the caller back to claim the new one.
    """
    try:
        tokens = await _spend_refresh_token(proxy, stored)
    except GrantUnavailable:
        # The refusal concerns the grant this refresh read. A reconnect may
        # have replaced it, and then its grant is the live one.
        current = await _load(proxy, user)
        if current.revision == stored.revision:
            raise
        return _replacement_token(current)
    for _ in range(_REFRESH_ATTEMPTS):
        rotated = dataclasses.replace(
            stored.grant,
            refresh_token=tokens.refresh_token or stored.grant.refresh_token,
            access_token=tokens.access_token,
            access_token_expires_at=_expires_at(tokens),
            scope=tokens.scope if tokens.scope is not None else stored.grant.scope,
        )
        revision = await token_vault.replace(
            user.user.user_id, proxy.name, proxy.url, rotated, expected_revision=stored.revision
        )
        if revision is not None:
            return tokens.access_token
        current = await _load(proxy, user)
        if not _same_refresh_token(current.grant, stored.grant):
            return _replacement_token(current)
        stored = current
    raise GatewayOAuthUnavailable("the grant kept changing while it was being refreshed")


def _replacement_token(current: StoredGrant) -> str:
    if _fresh(current.grant):
        return str(current.grant.access_token)
    raise _GrantReplaced


def _same_refresh_token(a: DelegatedGrant, b: DelegatedGrant) -> bool:
    return hmac.compare_digest(a.refresh_token.encode(), b.refresh_token.encode())


async def _spend_refresh_token(proxy: ExternalMCPProxy, stored: StoredGrant) -> OAuthToken:
    registration = await _client_for_grant(proxy, stored.grant)
    fields = {"grant_type": "refresh_token", "refresh_token": stored.grant.refresh_token}
    if stored.grant.resource:
        fields["resource"] = stored.grant.resource
    async with _http_client(proxy) as client:
        return await _token_request(client, proxy, stored.grant.token_endpoint, registration, fields)


async def forget_access_token(proxy: ExternalMCPProxy, user: CurrentUser, token: str) -> None:
    """Drop an access token the gateway refused, so the next use refreshes instead of retrying it."""
    try:
        stored = await token_vault.load(user.user.user_id, proxy.name, proxy.url)
        if stored is None or stored.grant.access_token != token:
            return
        await token_vault.replace(
            user.user.user_id,
            proxy.name,
            proxy.url,
            dataclasses.replace(stored.grant, access_token=None, access_token_expires_at=None),
            expected_revision=stored.revision,
        )
    except (token_vault.VaultError, encryption.CipherUnavailable):
        # The next use finds the same token, is refused again, and retries this.
        return


async def disconnect(proxy: ExternalMCPProxy, user: CurrentUser) -> bool:
    """Revoke the user's grant at the gateway (best effort) and delete it; return whether one existed."""
    try:
        stored = await token_vault.load(user.user.user_id, proxy.name, proxy.url)
    except (token_vault.VaultError, encryption.CipherUnavailable):
        # Without the grant there is nothing to revoke; Seizu's copy is still deleted.
        stored = None
    if stored is not None and stored.grant.revocation_endpoint:
        try:
            registration = await _client_for_grant(proxy, stored.grant)
            form = {"token": stored.grant.refresh_token, "token_type_hint": "refresh_token"}
            headers = {"Content-Type": "application/x-www-form-urlencoded"}
            _authenticate_client(proxy, registration, form, headers)
            async with _http_client(proxy) as client:
                async with client.stream(
                    "POST", stored.grant.revocation_endpoint, content=urlencode(form), headers=headers
                ) as response:
                    status = response.status_code
            if status != 200:
                logger.warning(
                    "Gateway for proxy %s refused to revoke a grant (%s); deleting Seizu's copy only",
                    proxy.name,
                    status,
                )
        except (GrantUnavailable, OAuthConnectError, encryption.CipherUnavailable, httpx2.HTTPError) as exc:
            # Revocation is a courtesy to the gateway; the grant is deleted regardless.
            logger.warning("Could not revoke a grant for proxy %s: %s", proxy.name, type(exc).__name__)
    return await token_vault.delete(user.user.user_id, proxy.name, proxy.url) > 0
