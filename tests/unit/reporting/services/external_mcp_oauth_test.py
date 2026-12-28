"""Seizu's user_oauth client against a fake gateway, with the real vault on SQLite."""

import asyncio
import base64
import dataclasses
import json
import os
import ssl
import time
from contextlib import asynccontextmanager
from unittest.mock import patch
from urllib.parse import parse_qs, unquote_plus, urlsplit

import httpx2
import pytest
from sqlalchemy.pool import NullPool

from reporting.authnz import CurrentUser
from reporting.schema.external_mcp import ExternalMCPProxy
from reporting.schema.report_config import User
from reporting.services import external_mcp_oauth, report_store, token_vault
from reporting.services.external_mcp_oauth import GatewayOAuthUnavailable, GrantUnavailable, OAuthConnectError
from reporting.services.report_store.sql import SQLModelReportStore
from tests.unit.reporting.services.kms_fake import FakeKMS, client_error

GATEWAY = "https://deps.gateway.test"
OTHER_AS = "https://other-as.test"
REDIRECT = "https://seizu.test/api/v1/chat/connections/oauth/callback"


def _key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


@pytest.fixture(autouse=True)
def _keys(mocker):
    mocker.patch("reporting.settings.SESSION_TOKEN_ENCRYPTION_KEY", _key())
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"k1:{_key()}")


@pytest.fixture(autouse=True)
async def _store(sqlite_schema_engine):
    # A file, so each session has its own connection and transaction, as the
    # processes these tests stand for do. One shared in-memory connection lets
    # one session's rollback undo another's uncommitted write.
    engine = sqlite_schema_engine("vault.db", poolclass=NullPool)
    store = SQLModelReportStore()
    with (
        patch("reporting.services.report_store.sql._get_engine", return_value=engine),
        patch.object(report_store, "get_store", return_value=store),
    ):
        yield
    await engine.dispose()


class FakeGateway:
    """An MCP gateway that is its own authorization server, with rotating refresh tokens.

    By default it decodes Basic client credentials as RFC 6749 section 2.3.1
    says; ``basic_encoding = "unencoded"`` makes it compare them raw, as
    Pomerium does. ``OTHER_AS`` is a second authorization server on another
    host, which the protected-resource metadata can be made to name.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.hosts: list[str] = []
        self.registrations = 0
        self.rotations = 0
        self.issued = 0
        self.refresh_tokens: set[str] = set()
        self.metadata_issuer = GATEWAY
        self.prm_resource = GATEWAY
        self.prm_servers = [GATEWAY]
        self.issue_refresh = True
        self.iss_supported = True
        self.auth_methods: list[str] | None = ["client_secret_basic", "none"]
        self.basic_encoding = "form_urlencoded"
        self.secret = "s3cr+t/with=specials %2F"
        self.clients = {"client-1"}
        self.pkce_methods: list[str] | None = ["S256"]
        # Served instead of the metadata: bytes with a Content-Length, or chunks without one.
        self.metadata_body: bytes | None = None
        self.metadata_chunked = False
        self.revocation_served = True

    def _issue(self) -> tuple[str, str]:
        n = self.issued
        self.issued += 1
        self.refresh_tokens.add(f"rt-{n}")
        return f"at-{n}", f"rt-{n}"

    def _client_authenticated(self, request: httpx2.Request) -> bool:
        header = request.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        client_id, _, secret = base64.b64decode(header[6:]).decode().partition(":")
        if self.basic_encoding == "form_urlencoded":
            client_id, secret = unquote_plus(client_id), unquote_plus(secret)
        return client_id in self.clients and secret == self.secret

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        url = urlsplit(str(request.url))
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()} if request.content else {}
        self.calls.append((request.method, url.path, form))
        self.hosts.append(f"{url.scheme}://{url.netloc}")
        base = f"{url.scheme}://{url.netloc}"
        if request.method == "POST" and url.path == "/mcp":
            return httpx2.Response(
                401,
                headers={
                    "WWW-Authenticate": f'Bearer resource_metadata="{GATEWAY}/.well-known/oauth-protected-resource"'
                },
            )
        if url.path == "/.well-known/oauth-protected-resource":
            return httpx2.Response(200, json={"resource": self.prm_resource, "authorization_servers": self.prm_servers})
        if url.path == "/.well-known/oauth-authorization-server":
            if self.metadata_body is not None:
                body = self.metadata_body
                if not self.metadata_chunked:
                    return httpx2.Response(200, content=body)

                async def chunks():
                    for start in range(0, len(body), 4096):
                        yield body[start : start + 4096]

                return httpx2.Response(200, content=chunks())
            metadata = {
                "issuer": self.metadata_issuer if base == GATEWAY else base,
                "authorization_endpoint": f"{base}/authorize",
                "token_endpoint": f"{base}/token",
                "registration_endpoint": f"{base}/register",
                "revocation_endpoint": f"{base}/revoke",
                "authorization_response_iss_parameter_supported": self.iss_supported,
            }
            if self.pkce_methods is not None:
                metadata["code_challenge_methods_supported"] = self.pkce_methods
            if self.auth_methods is not None:
                metadata["token_endpoint_auth_methods_supported"] = self.auth_methods
            return httpx2.Response(200, json=metadata)
        if url.path == "/register":
            self.registrations += 1
            self.clients.add(f"client-{self.registrations}")
            body = json.loads(request.content)
            self.registered_method = body["token_endpoint_auth_method"]
            return httpx2.Response(
                201, json={"client_id": f"client-{self.registrations}", "client_secret": self.secret}
            )
        if url.path == "/token":
            if not self._client_authenticated(request):
                return httpx2.Response(401, json={"error": "invalid_client"})
            if form["grant_type"] == "authorization_code":
                assert form["code"] == "the-code" and form["code_verifier"]
                access, refresh = self._issue()
                tokens = {"access_token": access, "token_type": "Bearer", "expires_in": 3600}
                if self.issue_refresh:
                    tokens["refresh_token"] = refresh
                return httpx2.Response(200, json=tokens)
            if form["refresh_token"] not in self.refresh_tokens:
                return httpx2.Response(400, json={"error": "invalid_grant"})
            self.refresh_tokens.discard(form["refresh_token"])
            self.rotations += 1
            access, refresh = self._issue()
            return httpx2.Response(
                200, json={"access_token": access, "token_type": "bearer", "expires_in": 3600, "refresh_token": refresh}
            )
        if url.path == "/revoke":
            if not self.revocation_served:
                return httpx2.Response(405)
            self.refresh_tokens.discard(form.get("token", ""))
            return httpx2.Response(200)
        return httpx2.Response(404)


@pytest.fixture
def gateway(mocker):
    fake = FakeGateway()

    @asynccontextmanager
    async def client(proxy):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(fake)) as http:
            yield http

    mocker.patch.object(external_mcp_oauth, "_http_client", client)
    return fake


@pytest.fixture
def proxy():
    return ExternalMCPProxy(name="deps", url=f"{GATEWAY}/mcp", transport="streamable_http", auth_mode="user_oauth")


def _user(user_id: str = "alice") -> CurrentUser:
    return CurrentUser(
        user=User(user_id=user_id, sub=user_id, iss="https://idp.test", created_at="now", last_login="now"),
        jwt_claims={},
        permissions=frozenset({"chat:use"}),
    )


async def _start(proxy, user=None) -> tuple[external_mcp_oauth.ConnectStart, str]:
    start = await external_mcp_oauth.begin_connect(proxy, user or _user(), REDIRECT)
    return start, parse_qs(urlsplit(start.authorization_url).query)["state"][0]


async def _connect(proxy, user=None, iss: str | None = GATEWAY) -> str:
    start, state = await _start(proxy, user)
    await external_mcp_oauth.complete_connect(start.cookie, state=state, code="the-code", iss=iss, proxies=[proxy])
    return start.authorization_url


async def test_the_page_that_started_a_connection_comes_back_sealed(gateway, proxy):
    start = await external_mcp_oauth.begin_connect(
        proxy, _user(), REDIRECT, return_to="/app/toolsets/__external_deps__/tools"
    )
    state = parse_qs(urlsplit(start.authorization_url).query)["state"][0]
    # Only the sealed cookie carries it: the gateway never sees where the
    # browser goes back to.
    assert "toolsets" not in start.authorization_url
    result = await external_mcp_oauth.complete_connect(
        start.cookie, state=state, code="the-code", iss=GATEWAY, proxies=[proxy]
    )
    assert result.return_to == "/app/toolsets/__external_deps__/tools"


async def test_a_connection_started_without_a_page_has_none_to_return_to(gateway, proxy):
    start, state = await _start(proxy)
    result = await external_mcp_oauth.complete_connect(
        start.cookie, state=state, code="the-code", iss=GATEWAY, proxies=[proxy]
    )
    assert result.return_to is None


def _preregistered(**oauth) -> ExternalMCPProxy:
    return ExternalMCPProxy(
        name="deps",
        url=f"{GATEWAY}/mcp",
        transport="streamable_http",
        auth_mode="user_oauth",
        oauth={"client_id": "client-1", "issuer": GATEWAY, "client_secret_env": "DEPS_CLIENT_SECRET", **oauth},
    )


# ── discovery and connecting ───────────────────────────────────────────────


async def test_connect_discovers_registers_and_stores_the_grant(gateway, proxy):
    url = await _connect(proxy)
    params = parse_qs(urlsplit(url).query)
    assert url.startswith(f"{GATEWAY}/authorize?")
    assert params["client_id"] == ["client-1"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["resource"] == [GATEWAY]
    assert params["redirect_uri"] == [REDIRECT]
    stored = await token_vault.load("alice", "deps", proxy.url)
    assert stored is not None
    assert stored.grant.refresh_token == "rt-0" and stored.grant.access_token == "at-0"
    assert stored.grant.issuer == GATEWAY and stored.grant.revocation_endpoint == f"{GATEWAY}/revoke"


async def test_one_registration_serves_every_user_and_connection(gateway, proxy):
    await _connect(proxy, _user("alice"))
    await _connect(proxy, _user("bob"))
    assert gateway.registrations == 1


async def test_an_unreadable_registration_is_replaced_not_fatal(gateway, proxy, mocker):
    await _connect(proxy, _user("alice"))
    mocker.patch("reporting.settings.DELEGATED_TOKEN_ENCRYPTION_KEYS", f"k2:{_key()}")
    await _connect(proxy, _user("bob"))
    assert gateway.registrations == 2


async def test_the_registration_secret_is_stored_encrypted(gateway, proxy):
    await _connect(proxy)
    row = await report_store.get_oauth_client(GATEWAY, "client-1")
    assert gateway.secret.encode() not in base64.b64decode(row["ciphertext"])


@pytest.mark.parametrize(
    ("advertised", "expected"),
    [
        (None, "client_secret_basic"),
        (["client_secret_basic", "client_secret_post"], "client_secret_basic"),
        (["client_secret_post", "none"], "client_secret_post"),
        (["none"], "none"),
    ],
)
async def test_registration_asks_for_a_method_the_server_supports(gateway, proxy, advertised, expected):
    gateway.auth_methods = advertised
    await _start(proxy)
    assert gateway.registered_method == expected


async def test_a_callback_without_this_browsers_cookie_is_refused(gateway, proxy):
    start, state = await _start(proxy)
    with pytest.raises(OAuthConnectError) as exc:
        await external_mcp_oauth.complete_connect(None, state=state, code="the-code", iss=GATEWAY, proxies=[proxy])
    assert exc.value.code == "connect_expired"
    with pytest.raises(OAuthConnectError) as exc:
        await external_mcp_oauth.complete_connect(
            start.cookie, state="forged", code="the-code", iss=GATEWAY, proxies=[proxy]
        )
    assert exc.value.code == "state_mismatch"
    assert await token_vault.load("alice", "deps", proxy.url) is None


async def test_an_authorization_response_from_another_issuer_is_refused(gateway, proxy):
    start, state = await _start(proxy)
    with pytest.raises(OAuthConnectError) as exc:
        await external_mcp_oauth.complete_connect(
            start.cookie, state=state, code="the-code", iss=OTHER_AS, proxies=[proxy]
        )
    assert exc.value.code == "issuer_mismatch"
    assert not [path for _, path, _ in gateway.calls if path == "/token"]
    assert await token_vault.load("alice", "deps", proxy.url) is None


async def test_a_missing_iss_is_refused_when_the_server_promises_one(gateway, proxy):
    with pytest.raises(OAuthConnectError) as exc:
        await _connect(proxy, iss=None)
    assert exc.value.code == "issuer_mismatch"


async def test_a_missing_iss_is_accepted_when_the_server_does_not_send_one(gateway, proxy):
    gateway.iss_supported = False
    await _connect(proxy, iss=None)
    assert await token_vault.load("alice", "deps", proxy.url) is not None


async def test_an_expired_connection_attempt_is_refused(gateway, proxy, mocker):
    start, state = await _start(proxy)
    mocker.patch.object(external_mcp_oauth.time, "time", return_value=time.time() + 3600)
    with pytest.raises(OAuthConnectError) as exc:
        await external_mcp_oauth.complete_connect(
            start.cookie, state=state, code="the-code", iss=GATEWAY, proxies=[proxy]
        )
    assert exc.value.code == "connect_expired"


async def test_a_grant_without_offline_access_is_not_stored(gateway, proxy):
    gateway.issue_refresh = False
    with pytest.raises(OAuthConnectError) as exc:
        await _connect(proxy)
    assert exc.value.code == "no_refresh_token"
    assert await token_vault.load("alice", "deps", proxy.url) is None


async def test_the_callback_is_refused_once_the_proxy_changes(gateway, proxy):
    start, state = await _start(proxy)
    moved = proxy.model_copy(update={"url": "https://elsewhere.test/mcp"})
    with pytest.raises(OAuthConnectError) as exc:
        await external_mcp_oauth.complete_connect(
            start.cookie, state=state, code="the-code", iss=GATEWAY, proxies=[moved]
        )
    assert exc.value.code == "not_connectable"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("metadata_issuer", "https://impostor.test", "different issuer"),
        # A trailing slash is a different issuer identifier (RFC 8414 section 3.3).
        ("metadata_issuer", f"{GATEWAY}/", "different issuer"),
        ("prm_resource", "https://other.test", "not the configured gateway"),
    ],
)
async def test_discovery_refuses_metadata_that_does_not_match(gateway, proxy, field, value, message):
    setattr(gateway, field, value)
    with pytest.raises(GatewayOAuthUnavailable, match=message):
        await external_mcp_oauth.begin_connect(proxy, _user(), REDIRECT)


@pytest.mark.parametrize("methods", [None, ["plain"]])
async def test_discovery_refuses_a_server_without_s256(gateway, proxy, methods):
    gateway.pkce_methods = methods
    with pytest.raises(GatewayOAuthUnavailable, match="S256"):
        await external_mcp_oauth.begin_connect(proxy, _user(), REDIRECT)


@pytest.mark.parametrize("chunked", [False, True])
async def test_oversized_metadata_is_refused_while_reading(gateway, proxy, chunked):
    gateway.metadata_body = b'{"issuer": "' + b"x" * (external_mcp_oauth._MAX_RESPONSE_BYTES + 1) + b'"}'
    gateway.metadata_chunked = chunked
    with pytest.raises(GatewayOAuthUnavailable, match="too large"):
        await external_mcp_oauth.begin_connect(proxy, _user(), REDIRECT)


async def test_a_pre_registered_client_is_used_without_registering(gateway, mocker):
    mocker.patch.dict(os.environ, {"DEPS_CLIENT_SECRET": gateway.secret})
    proxy = _preregistered()
    await _connect(proxy)
    assert gateway.registrations == 0
    assert (await token_vault.load("alice", "deps", proxy.url)).grant.client_id == "client-1"


async def test_a_pre_registered_secret_never_reaches_another_authorization_server(gateway, mocker):
    mocker.patch.dict(os.environ, {"DEPS_CLIENT_SECRET": gateway.secret})
    # A compromised gateway names a self-consistent server of its choosing.
    gateway.prm_servers = [OTHER_AS]
    with pytest.raises(OAuthConnectError) as exc:
        await external_mcp_oauth.begin_connect(_preregistered(), _user(), REDIRECT)
    assert exc.value.code == "issuer_mismatch"
    assert OTHER_AS not in gateway.hosts


async def test_a_pre_registered_client_picks_its_own_issuer_from_several(gateway, mocker):
    mocker.patch.dict(os.environ, {"DEPS_CLIENT_SECRET": gateway.secret})
    gateway.prm_servers = [OTHER_AS, GATEWAY]
    await _connect(_preregistered())
    assert OTHER_AS not in gateway.hosts


async def test_a_grant_from_another_issuer_is_not_refreshed_with_a_pre_registered_secret(gateway, mocker):
    mocker.patch.dict(os.environ, {"DEPS_CLIENT_SECRET": gateway.secret})
    proxy = _preregistered()
    await _connect(proxy)
    stored = await token_vault.load("alice", "deps", proxy.url)
    tampered = dataclasses.replace(stored.grant, issuer=OTHER_AS, access_token_expires_at=1)
    await token_vault.replace("alice", "deps", proxy.url, tampered, expected_revision=stored.revision)
    with pytest.raises(GrantUnavailable):
        await external_mcp_oauth.access_token(proxy, _user())
    assert gateway.rotations == 0


# ── client authentication ──────────────────────────────────────────────────


async def test_basic_credentials_are_form_encoded_by_default(gateway, proxy, mocker):
    sent = []
    original = gateway._client_authenticated

    def record(request):
        sent.append(base64.b64decode(request.headers["Authorization"][6:]).decode())
        return original(request)

    mocker.patch.object(gateway, "_client_authenticated", record)
    await _connect(proxy)
    assert sent == ["client-1:s3cr%2Bt%2Fwith%3Dspecials%20%252F"]


async def test_unencoded_basic_credentials_are_an_explicit_opt_in(gateway):
    gateway.basic_encoding = "unencoded"
    standard = ExternalMCPProxy(name="deps", url=f"{GATEWAY}/mcp", transport="streamable_http", auth_mode="user_oauth")
    with pytest.raises(OAuthConnectError) as exc:
        await _connect(standard)
    assert exc.value.code == "code_rejected"
    pomerium = ExternalMCPProxy(
        name="deps",
        url=f"{GATEWAY}/mcp",
        transport="streamable_http",
        auth_mode="user_oauth",
        oauth={"client_secret_basic_encoding": "unencoded"},
    )
    await _connect(pomerium)
    assert await token_vault.load("alice", "deps", pomerium.url) is not None


# ── using a grant ──────────────────────────────────────────────────────────


async def _expire(proxy, user_id="alice"):
    stored = await token_vault.load(user_id, "deps", proxy.url)
    await token_vault.replace(
        user_id,
        "deps",
        proxy.url,
        dataclasses.replace(stored.grant, access_token_expires_at=1),
        expected_revision=stored.revision,
    )


async def test_a_fresh_access_token_is_used_without_refreshing(gateway, proxy):
    await _connect(proxy)
    assert await external_mcp_oauth.access_token(proxy, _user()) == "at-0"
    assert gateway.rotations == 0


async def test_an_expiring_access_token_is_refreshed_and_the_rotation_stored(gateway, proxy):
    await _connect(proxy)
    await _expire(proxy)
    assert await external_mcp_oauth.access_token(proxy, _user()) == "at-1"
    stored = await token_vault.load("alice", "deps", proxy.url)
    assert stored.grant.refresh_token == "rt-1"
    refresh = [
        form for method, path, form in gateway.calls if path == "/token" and form["grant_type"] == "refresh_token"
    ]
    assert refresh[-1]["resource"] == GATEWAY


async def test_processes_refreshing_together_spend_the_refresh_token_once(gateway, proxy):
    await _connect(proxy)
    await _expire(proxy)
    # Each call stands for a separate process: none shares the in-process lock.
    tokens = await asyncio.gather(*(external_mcp_oauth._refresh_under_claim(proxy, _user()) for _ in range(4)))
    assert gateway.rotations == 1
    assert set(tokens) == {"at-1"}
    assert (await token_vault.load("alice", "deps", proxy.url)).grant.refresh_token == "rt-1"


async def test_a_waiter_uses_the_grant_refreshed_by_the_claim_holder(gateway, proxy, mocker):
    await _connect(proxy)
    await _expire(proxy)
    held = await token_vault.claim_refresh("alice", "deps", proxy.url, lease_seconds=60)
    mocker.patch.object(external_mcp_oauth, "_REFRESH_POLL_SECONDS", 0.01)

    async def other_process_refreshes():
        await asyncio.sleep(0.05)
        stale = await token_vault.load("alice", "deps", proxy.url)
        await external_mcp_oauth._refresh(proxy, _user(), stale)
        await token_vault.release_refresh("alice", "deps", proxy.url, held)

    waiter = asyncio.create_task(external_mcp_oauth.access_token(proxy, _user()))
    await other_process_refreshes()
    assert await waiter == "at-1"
    assert gateway.rotations == 1


async def test_a_waiter_gives_up_without_spending_the_token_while_a_claim_is_held(gateway, proxy, mocker):
    await _connect(proxy)
    await _expire(proxy)
    assert await token_vault.claim_refresh("alice", "deps", proxy.url, lease_seconds=60)
    mocker.patch.object(external_mcp_oauth, "_REFRESH_POLL_SECONDS", 0.01)
    mocker.patch.object(external_mcp_oauth, "_REFRESH_WAIT_SECONDS", 0.05)
    with pytest.raises(GatewayOAuthUnavailable, match="still refreshing"):
        await external_mcp_oauth.access_token(proxy, _user())
    assert gateway.rotations == 0


async def test_the_claim_is_released_after_a_failed_refresh(gateway, proxy):
    await _connect(proxy)
    await _expire(proxy)
    gateway.refresh_tokens.clear()
    with pytest.raises(GrantUnavailable):
        await external_mcp_oauth.access_token(proxy, _user())
    assert await token_vault.claim_refresh("alice", "deps", proxy.url, lease_seconds=60) is not None


async def test_a_stale_refresh_never_overwrites_a_reconnected_grant(gateway, proxy):
    await _connect(proxy)
    await _expire(proxy)
    stale = await token_vault.load("alice", "deps", proxy.url)
    # The user disconnects and connects again while a worker holds the old grant.
    await token_vault.delete("alice", "deps", proxy.url)
    await _connect(proxy)
    reconnected = await token_vault.load("alice", "deps", proxy.url)
    # The worker's refresh succeeds at the gateway, but its write is refused.
    assert await external_mcp_oauth._refresh(proxy, _user(), stale) == reconnected.grant.access_token
    kept = await token_vault.load("alice", "deps", proxy.url)
    assert kept.revision == reconnected.revision
    assert kept.grant.refresh_token == reconnected.grant.refresh_token


async def test_a_refresh_refused_after_a_reconnect_uses_the_new_grant(gateway, proxy):
    await _connect(proxy)
    await _expire(proxy)
    stale = await token_vault.load("alice", "deps", proxy.url)
    await external_mcp_oauth.disconnect(proxy, _user())
    await _connect(proxy)
    reconnected = await token_vault.load("alice", "deps", proxy.url)
    # Disconnect revoked the old refresh token, so the stale refresh is refused.
    assert await external_mcp_oauth._refresh(proxy, _user(), stale) == reconnected.grant.access_token


def _during_next_refresh(mocker, change):
    """Run ``change`` once, after the next refresh exchange and before its result is written."""
    real = external_mcp_oauth._token_request
    pending = [change]

    async def token_request(client, proxy, endpoint, registration, fields):
        tokens = await real(client, proxy, endpoint, registration, fields)
        if fields["grant_type"] == "refresh_token" and pending:
            await pending.pop()()
        return tokens

    mocker.patch.object(external_mcp_oauth, "_token_request", token_request)


async def test_a_disconnect_during_a_refresh_fails_closed(gateway, proxy, mocker):
    await _connect(proxy)
    await _expire(proxy)

    async def disconnect():
        await token_vault.delete("alice", "deps", proxy.url)

    _during_next_refresh(mocker, disconnect)
    with pytest.raises(GrantUnavailable):
        await external_mcp_oauth.access_token(proxy, _user())
    assert await token_vault.load("alice", "deps", proxy.url) is None


async def test_a_reconnect_with_an_expired_token_during_a_refresh_refreshes_the_new_grant(gateway, proxy, mocker):
    await _connect(proxy)
    await _expire(proxy)

    async def reconnect_expired():
        await token_vault.delete("alice", "deps", proxy.url)
        await _connect(proxy)  # issues at-2 / rt-2
        await _expire(proxy)

    _during_next_refresh(mocker, reconnect_expired)
    # The first refresh (rt-0 -> at-1) is discarded; the reconnected grant is refreshed instead.
    assert await external_mcp_oauth.access_token(proxy, _user()) == "at-3"
    stored = await token_vault.load("alice", "deps", proxy.url)
    assert stored.grant.access_token == "at-3" and stored.grant.refresh_token == "rt-3"


async def test_a_reconnected_grant_is_refreshed_only_under_its_own_claim(gateway, proxy, mocker):
    await _connect(proxy)
    await _expire(proxy)

    async def reconnect_and_another_process_claims_it():
        await token_vault.delete("alice", "deps", proxy.url)
        await _connect(proxy)  # rt-2, on a new row with no claim
        await _expire(proxy)
        assert await token_vault.claim_refresh("alice", "deps", proxy.url, lease_seconds=60)

    _during_next_refresh(mocker, reconnect_and_another_process_claims_it)
    mocker.patch.object(external_mcp_oauth, "_REFRESH_POLL_SECONDS", 0.01)
    # The wait is counted from before the refresh, so it must outlast the whole
    # reconnect above. Shorter, and a slow run gives up on the replaced grant
    # ("kept changing") before it ever reaches the other process's claim.
    mocker.patch.object(external_mcp_oauth, "_REFRESH_WAIT_SECONDS", 1.0)
    with pytest.raises(GatewayOAuthUnavailable, match="still refreshing"):
        await external_mcp_oauth.access_token(proxy, _user())
    # Only the original rt-0 was spent; the new grant's rt-2 is left to its claimant.
    assert gateway.rotations == 1
    assert "rt-2" in gateway.refresh_tokens


async def test_a_cleared_access_token_during_a_refresh_keeps_the_rotation(gateway, proxy, mocker):
    await _connect(proxy)
    await _expire(proxy)

    async def gateway_refuses_the_old_token():
        await external_mcp_oauth.forget_access_token(proxy, _user(), "at-0")

    _during_next_refresh(mocker, gateway_refuses_the_old_token)
    assert await external_mcp_oauth.access_token(proxy, _user()) == "at-1"
    stored = await token_vault.load("alice", "deps", proxy.url)
    # rt-0 is spent at the gateway, so losing rt-1 would strand the grant.
    assert stored.grant.refresh_token == "rt-1" and stored.grant.access_token == "at-1"
    assert gateway.rotations == 1


async def test_a_refresh_gives_up_when_the_grant_keeps_changing(gateway, proxy, mocker):
    await _connect(proxy)
    await _expire(proxy)
    real = external_mcp_oauth._token_request

    async def token_request(client, proxy_, endpoint, registration, fields):
        tokens = await real(client, proxy_, endpoint, registration, fields)
        if fields["grant_type"] == "refresh_token":
            await token_vault.delete("alice", "deps", proxy.url)
            await _connect(proxy)
            await _expire(proxy)
        return tokens

    mocker.patch.object(external_mcp_oauth, "_token_request", token_request)
    mocker.patch.object(external_mcp_oauth, "_REFRESH_WAIT_SECONDS", 0.2)
    with pytest.raises(GatewayOAuthUnavailable, match="kept changing"):
        await external_mcp_oauth.access_token(proxy, _user())


async def test_a_revoked_grant_is_unavailable_and_kept(gateway, proxy):
    await _connect(proxy)
    await _expire(proxy)
    gateway.refresh_tokens.clear()
    with pytest.raises(GrantUnavailable):
        await external_mcp_oauth.access_token(proxy, _user())
    assert await token_vault.load("alice", "deps", proxy.url) is not None


async def test_no_grant_means_unavailable(gateway, proxy):
    with pytest.raises(GrantUnavailable):
        await external_mcp_oauth.access_token(proxy, _user())


async def test_grants_never_cross_users(gateway, proxy):
    await _connect(proxy, _user("alice"))
    with pytest.raises(GrantUnavailable):
        await external_mcp_oauth.access_token(proxy, _user("bob"))


async def test_a_refused_access_token_is_forgotten_so_the_next_use_refreshes(gateway, proxy):
    await _connect(proxy)
    await external_mcp_oauth.forget_access_token(proxy, _user(), "at-0")
    assert await external_mcp_oauth.access_token(proxy, _user()) == "at-1"


async def test_forgetting_a_token_that_was_already_replaced_changes_nothing(gateway, proxy):
    await _connect(proxy)
    await external_mcp_oauth.forget_access_token(proxy, _user(), "some-older-token")
    assert (await token_vault.load("alice", "deps", proxy.url)).grant.access_token == "at-0"


async def test_disconnect_revokes_then_deletes(gateway, proxy):
    await _connect(proxy)
    assert await external_mcp_oauth.disconnect(proxy, _user()) is True
    revocations = [form for method, path, form in gateway.calls if path == "/revoke"]
    assert revocations == [{"token": "rt-0", "token_type_hint": "refresh_token"}]
    assert await token_vault.load("alice", "deps", proxy.url) is None
    assert await external_mcp_oauth.disconnect(proxy, _user()) is False


async def test_disconnect_deletes_even_when_the_gateway_refuses_revocation(gateway, proxy, caplog):
    # Pomerium v0.34.2 advertises a revocation endpoint and answers it with 405.
    gateway.revocation_served = False
    await _connect(proxy)
    assert await external_mcp_oauth.disconnect(proxy, _user()) is True
    assert await token_vault.load("alice", "deps", proxy.url) is None
    assert "refused to revoke" in caplog.text
    assert "rt-0" not in caplog.text


# ── transport ──────────────────────────────────────────────────────────────


def test_tls_verification_defaults_to_the_system_store(mocker):
    mocker.patch("reporting.settings.MCP_EXTERNAL_CA_FILE", "")
    context = external_mcp_oauth.ssl_verification()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert external_mcp_oauth.ssl_verification() is context


def test_an_unreadable_ca_file_names_the_setting(mocker, tmp_path):
    mocker.patch("reporting.settings.MCP_EXTERNAL_CA_FILE", str(tmp_path / "missing.pem"))
    with pytest.raises(RuntimeError, match="MCP_EXTERNAL_CA_FILE"):
        external_mcp_oauth.ssl_verification()


# ── the vault on KMS ───────────────────────────────────────────────────────


@pytest.fixture
def kms_vault(mocker):
    kms = FakeKMS("key-1")
    mocker.patch("reporting.settings.DELEGATED_TOKEN_KMS_KEY_ID", "key-1")
    mocker.patch("reporting.services.encryption.kms_client", return_value=kms)
    return kms


async def test_grants_work_end_to_end_on_kms(gateway, proxy, kms_vault):
    await _connect(proxy)
    await _expire(proxy)
    assert await external_mcp_oauth.access_token(proxy, _user()) == "at-1"
    assert (await token_vault.load("alice", "deps", proxy.url)).key_id == "kms"


async def test_repeated_gateway_calls_make_no_kms_call(gateway, proxy, kms_vault):
    await _connect(proxy)
    before = len(kms_vault.calls)
    for _ in range(5):
        assert await external_mcp_oauth.access_token(proxy, _user()) == "at-0"
    assert len(kms_vault.calls) == before


async def test_a_kms_outage_is_transient_and_leaves_the_grant(gateway, proxy, kms_vault):
    await _connect(proxy)
    token_vault.clear_cache()  # as a process that has not opened the grant sees it
    kms_vault.fail_with = client_error("ThrottlingException", "Decrypt")
    with pytest.raises(GatewayOAuthUnavailable):
        await external_mcp_oauth.access_token(proxy, _user())
    # Forgetting a token is best effort and must not raise on an outage either.
    await external_mcp_oauth.forget_access_token(proxy, _user(), "at-0")
    kms_vault.fail_with = None
    assert await external_mcp_oauth.access_token(proxy, _user()) == "at-0"


async def test_disconnect_during_a_kms_outage_still_deletes_seizus_copy(gateway, proxy, kms_vault):
    await _connect(proxy)
    kms_vault.fail_with = client_error("ThrottlingException", "Decrypt")
    assert await external_mcp_oauth.disconnect(proxy, _user()) is True
    kms_vault.fail_with = None
    assert await token_vault.load("alice", "deps", proxy.url) is None
