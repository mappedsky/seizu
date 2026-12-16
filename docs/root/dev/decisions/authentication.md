# Authentication decisions (`AUTH`)

Decisions behind identity resolution and the OIDC configuration guards. For
configuration, see the [security guidance](../../install/security.md) and the
[backend settings reference](../../install/backend.md).

Primary code: `reporting/authnz/__init__.py`, `reporting/services/oauth_client.py`,
`reporting/routes/auth.py`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [AUTH-001](#auth-001) | A split-hostname issuer mismatch is reported, never reconciled |
| [AUTH-002](#auth-002) | The dev stack reaches Authentik only as `localhost:9000` |
| [AUTH-003](#auth-003) | Optional local services reuse Authentik without reusing Seizu's client — superseded by AUTH-004 |
| [AUTH-004](#auth-004) | The local MCP gateway is Pomerium, with its own Authentik clients |
<!-- /decision-index -->

<a id="auth-001"></a>

## AUTH-001 — A split-hostname issuer mismatch is reported, never reconciled

**Applies to:** `oauth_client.verify_issuer_consistency`, `OIDC_INTERNAL_AUTHORITY`

Durable identity is `(iss, sub)` exactly as the token carries it. When
`OIDC_INTERNAL_AUTHORITY` differs from `OIDC_AUTHORITY` and the two authorities
advertise different issuers, Seizu logs the mismatch at startup (fatal only
under `OIDC_REQUIRE_CONSISTENT_ISSUER`) and otherwise leaves the two identities
alone. It does **not** rewrite the internal issuer to the external one before
`get_or_create_user`.

**Why the guard exists:** an IDP that derives its issuer from the request host —
Authentik does — forks one human into two user records, one per authentication
path, and every owner-scoped surface diverges silently: private reports, query
history, chat threads (namespaced by `user_id`), scheduled chats, and MCP action
confirmations. The observed symptom is an MCP-initiated confirmation that 404s
as "Confirmation not found" when opened in the browser, with no other signal
anywhere. The startup comparison turns a class of mystery duplicate accounts
into one line in the deploy log.

**Why not canonicalize the issuer:** aliasing the internal issuer onto the
external one would silently make user identity a function of mutable deployment
config — editing `OIDC_AUTHORITY`, or dropping the internal one, would re-key
every existing record. Nothing in the token proves the two URLs are the same
IDP; only the IDP's own configuration does. Pinning `JWT_ISSUER` is not a fix
either: it pins exactly one value, so the *other* path 401s outright. With two
issuers in play there is no correct single setting, so the fix belongs at the
IDP, and Seizu's job is to say so loudly.

**Why best-effort, and advisory by default:** the backend frequently cannot
reach the external hostname — that unreachability is the entire reason
`OIDC_INTERNAL_AUTHORITY` exists — so an unverifiable check downgrades to a
warning rather than taking the app down, and an already-running deployment with
this shape keeps serving while it is fixed.

**Don't:** make the check fatal by default, block startup on a discovery fetch
failure, or normalize `iss` anywhere between token validation and
`get_or_create_user`.

<a id="auth-002"></a>

## AUTH-002 — The dev stack reaches Authentik only as `localhost:9000`

**Applies to:** `scripts/dev_oidc_loopback.py`, `scripts/dev_entrypoint.sh`

The backend container runs a stdlib forwarder on its own loopback `:9000` to
`authentik-server:9000` (`DEV_OIDC_LOOPBACK_TARGET`), so discovery and token
exchange use the URL the browser, MCP clients and CLI use;
`OIDC_INTERNAL_AUTHORITY` is unset in dev and `JWKS_URL` points at
`localhost:9000`.

**Why:** Authentik has no fixed-issuer setting — `iss` and every endpoint
follow the request `Host` — so a second hostname forks one login into two users
(AUTH-001), which made MCP-initiated confirmations unopenable from the dev
browser. This is split-horizon DNS in miniature, as production solves it.

**Supervised, and gated.** `dev_entrypoint.sh` supervises forwarder and gunicorn
together (whichever exits takes the container down; SIGTERM is forwarded), or a
dead forwarder leaves a healthy-looking container with auth broken. Because
that ties the container's life to the forwarder, it runs only under
`DEVELOPMENT_ONLY_REQUIRE_AUTH` (parsed as `bool_env` does).

**Rejected:**

- **Spoofing `Host` on OIDC calls:** over HTTPS it needs a certificate for one name and SNI for the other, and `Host`-routing proxies may answer 421.
- **A name resolving to `127.0.0.1` (`idp.localtest.me`) plus a network alias:** the issuer includes the port, so a quickstart forwarding a different port re-forks it, and first run depends on public DNS (fails offline and under rebinding protection).
- **A `socat` sidecar sharing the backend's namespace** (the original): after the backend is recreated (the chat harness does this routinely) the sidecar reports `running` while attached to the dead namespace, and discovery gets connection refused.

**Don't:** add a second hostname for Authentik to the dev config, even "just for
the backend". Binding both `127.0.0.1` and `::1` is load-bearing: `localhost`
resolves to `::1` first in the container.

<a id="auth-003"></a>

## AUTH-003 — Optional local services reuse Authentik without reusing Seizu's client — superseded by AUTH-004

The local external MCP proxy was Obot, with its own
confidential Authentik client, and `make external_mcp_login` stored a
single-user proxy bearer in `.env`. Pomerium replaced Obot, and Seizu's own
`user_oauth` client replaced the login script; the separate-client principle
carries forward.

<a id="auth-004"></a>

## AUTH-004 — The local MCP gateway is Pomerium, with its own Authentik clients

**Applies to:** `.config/dev/external-mcp-gateway/`,
`.config/dev/authentik/blueprints/external-mcp-gateway.yaml`, the `external-mcp`
Compose profile

**What it is:** Pomerium Core fronts every dev MCP server.

- **Its own Authentik clients.** It signs users in through
  `seizu-external-mcp-gateway`, and the whoami route's upstream grant uses
  `seizu-external-mcp-whoami`. Both are confidential clients separate from
  Seizu's public PKCE/device client, in the same tenant, so sign-in is still one
  SSO session.
- **`localhost:9000` through a forwarder.** Like the backend (AUTH-002), the
  gateway container reaches Authentik as `localhost:9000` through a supervised
  socat forwarder. That is why its image copies Pomerium's distroless binary
  onto Debian.
- **Its own CA.** Pomerium v0.34.2 builds its MCP metadata URLs with a fixed
  `https` scheme (`internal/mcp/handler_metadata.go`). With `insecure_server`
  on `http://localhost:8450-8454` it still advertised
  `https://localhost:8451` as issuer and endpoints, which Seizu rejects as
  another origin and the browser cannot reach. So the gateway serves HTTPS from
  a CA it generates. Seizu trusts that CA through `MCP_EXTERNAL_CA_FILE`.
- **Browsers accept the warning; they never trust the CA.** A trusted root is a
  standing risk on the developer's machine, beyond this project, and the browser
  reaches the gateway only while connecting an account. So the docs ask users
  to accept the certificate warning on those visits, and nothing installs the
  CA into a browser or system store.
- **A CA that vouches for nothing else.** Seizu does trust it, for external MCP
  traffic. It is name-constrained to `localhost.pomerium.io` (IP addresses
  excluded), and its key is generated outside the bind mount and deleted once
  the server certificate is signed. OpenSSL and NSS both rejected an
  out-of-scope certificate from a CA built this way. The cost: nothing can renew
  the certificate, so it is replaced together with the CA near expiry.

**Why Pomerium:** among the open-source gateways evaluated in #312, it is the
one that acts as its own MCP OAuth server, with 365-day client-bound refresh
tokens. It also stores per-user upstream grants by user ID and exposes
per-route connection status. Running it locally means dev exercises the same
`user_oauth` path as production.

**Why the gateway client's refresh token is not rotated on every use:** every
route a user connects in one sign-in carries a copy of it. Authentik's default
revokes that copy at the first route's refresh and strands the rest (AGT-060).
The blueprint therefore sets a 365-day lifetime and a seven-day renewal
threshold.

**Don't:**
- point the gateway at `authentik-server:9000` (AUTH-001);
- reuse Seizu's client for the gateway;
- set the gateway client's `refresh_token_threshold` back to `seconds=0`.
