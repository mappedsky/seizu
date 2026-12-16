# Chat agent: external MCP servers (`AGT`)

How the agent reaches MCP servers Seizu does not host: transport, discovery,
confirmation and per-user authorization. Part of the
[chat agent log](../chat-agent.md); IDs are shared across its files.

Primary code: `reporting/services/external_mcp.py`,
`reporting/services/external_mcp_oauth.py`,
`reporting/routes/chat_connections.py`. Operator docs:
`docs/root/install/external-mcp.md`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [AGT-010](#agt-010) | External MCP confirmation uses annotations with a local override |
| [AGT-036](#agt-036) | Package metadata comes from an external MCP, because nothing else can supply it |
| [AGT-038](#agt-038) | External discovery is memoized per turn, cached across turns only on request |
| [AGT-048](#agt-048) | Gateways own upstream user grants; service tokens renew automatically — superseded by AGT-059 |
| [AGT-049](#agt-049) | External Streamable HTTP negotiates modern-first |
| [AGT-059](#agt-059) | Users delegate to Seizu through the gateway's OAuth; Seizu holds that grant |
| [AGT-060](#agt-060) | The connect callback trusts only its own browser and issuer, and one process refreshes a grant at a time |
| [AGT-063](#agt-063) | Keep HTTP connections alive between MCP requests |
<!-- /decision-index -->

<a id="agt-010"></a>

## AGT-010 — External MCP confirmation uses annotations with a local override

**Applies to:** `reporting/services/external_mcp.py`,
`mcp_runtime.list_tools_for_user(chat_safe_only=True)`

External tools are agent-only, namespaced `ext__<proxy>__<tool>`, and gated per
tool: an exact match in `MCP_EXTERNAL_CONFIRMATION_REQUIRED_TOOLS` always
confirms; otherwise `readOnlyHint:true`, or the full profile
`destructiveHint:false` + `idempotentHint:true` + `openWorldHint:false`, does
not; any explicit mutation or risk hint does; anything incomplete falls back to
the proxy's `require_confirmation` (default true). Built-ins' bypass permission
and audit apply. The sandbox sub-agent gets only tools this classifies as
confirmation-free. Every discovery and call builds a fresh transport and headers
for one user.

**Why:** MCP hints are more precise than treating a whole proxy as mutating, but
advisory — so they are accepted only from operator-configured proxies, with a
local force-confirm list and a fail-closed fallback. Pooled connections would
let one user's headers carry the next user's call (confused deputy).

The `/app/toolsets` catalog shows proxies and their discovered tools as
read-only synthetic toolsets — observability and a skill-authoring aid, not
federation: they never appear in Seizu's own `tools/list`, and catalog routes
don't execute them. An OAuth challenge shows a synthetic `seizu_authenticate`
tool. External property names are kept verbatim (`perPage`); lower_snake_case
applies only to Seizu-authored tools.

<a id="agt-036"></a>

## AGT-036 — Package metadata comes from an external MCP, because nothing else can supply it

**Applies to:** the `external-mcp-deps` Compose service
(`ghcr.io/mappedsky/depsdevmcp`), `MCP_EXTERNAL_PROXIES`

The graph records which package versions are installed, not what a package
declares it requires. That registry metadata comes from deps.dev through the
`depsdevmcp` external MCP server: nine read-only tools (`ext__deps__depsdev_*`,
all `readOnlyHint`, so unconfirmed under AGT-010), with a process-local cache
(0.36s cold, 0.16s warm). Only a package name and version leave the network.

**Why:** a reachability sub-agent filled the gap from memory (*"botocore pins
urllib3 < 1.27 historically… But this is a fictional future scenario"*) — a
security verdict resting on recall, AGT-016 one layer down. The sandbox has no
egress at all (pypi.org and DNS both fail), and third-party egress belongs in
a component the operator runs, not the Seizu backend.

- **Transport:** Seizu speaks `sse`/`streamable_http`. Adding stdio would mean a process spawn per call under the no-pooling rule and move egress into the backend; upstream added streamable HTTP instead. It listens on loopback by default, so the container sets `DEPSDEVMCP_HTTP_ADDRESS=0.0.0.0:8080`.
- **A skill must declare the tools**, or under progressive disclosure nothing directs a sub-agent to them: `cve_response/dependency_provenance`, and `repo_cve_reachability` with `find_dependency_path`, `get_requirements` and a rule never to state a pin from memory. Verified: six `get_requirements` calls in place of recall. `find_dependency_path` is so far exercised only by its tests.
- **Known gap:** no "does X pull in Y, and by what path" answer; a sub-agent walks the resolved graph in `run_python`.

<a id="agt-038"></a>

## AGT-038 — External discovery is memoized per turn, cached across turns only on request

**Applies to:** `external_mcp.discovery_scope` / `begin_discovery_scope` /
`discover_proxy_tools` / `invalidate_discovery_cache`,
`MCP_EXTERNAL_DISCOVERY_TTL_SECONDS`

Discovery (transport, `initialize`, paginated `tools/list`) was repeated five to
ten times a turn. Two layers sit in front of it:

- A **scope memo** opened by `chat_agent_node`, `dispatcher_node`, the distributed step worker and the MCP middleware — one identity, one turn, so it cannot be wrong. Always on.
- A **TTL cache** (`MCP_EXTERNAL_DISCOVERY_TTL_SECONDS`, default `0` = off; 512 entries, LRU), dropped for a user when an upstream refuses them. It can be wrong — a lost tool stays listed until expiry — which is why it is opt-in. Neither is authorization (AGT-002): calls are still checked.

**Both key on the user.** A listing is what *that* delegated identity may see.
**Don't** widen the key for hit rate. The memo is also what made resolving
`allowed-tools` in `resources/list` affordable (AGT-062).

<a id="agt-048"></a>

## AGT-048 — Gateways own upstream user grants; service tokens renew automatically — superseded by AGT-059

Per-user access was an identity-assertion contract: Seizu sent the user's OIDC
`(issuer, subject)` or a mapped claim as headers over an M2M bearer or mesh
authentication, and the gateway mapped it to its own upstream grant. Evaluation
in [#312](https://github.com/mappedsky/seizu/issues/312) found no open-source
gateway implementing that safely. The service-token rules carry forward into
AGT-059.

<a id="agt-049"></a>

## AGT-049 — External Streamable HTTP negotiates modern-first

**Applies to:** `external_mcp`, `external_mcp_elicitation.ClientSession`,
`ExternalMCPProxy.protocol_mode`

Streamable HTTP tries modern `server/discover` before a bounded legacy
handshake; SSE stays legacy; `protocol_mode: legacy` forces the handshake. Each
operation still gets a fresh owner-scoped transport.

**Why:** always initializing pins the client to the handshake era, losing
stateless requests and input-required results. Fallback happens only on
compatibility failures — never on auth, rate limits, outages, timeouts or
disjoint versions. The SDK's private negotiation helper is isolated in our
session adapter with wire-level tests, and we use the session API rather than
the SDK's automatic input-required continuation, which would break AGT-059's
no-replay rule.

**A modern call lists tools first**, stopping at the page naming the tool. The
2026-07-28 revision requires arguments marked `x-mcp-header` to be repeated as
`Mcp-Param-*` headers, and the SDK learns that only from a listing on the same
session; without it GitHub's server refused every repository tool (`-32020
header mismatch`). Priming from the discovery cache has no public SDK hook and
could send stale headers.

<a id="agt-059"></a>

## AGT-059 — Users delegate to Seizu through the gateway's OAuth; Seizu holds that grant

**Applies to:** `token_vault`, `encryption`, `external_mcp`, `external_mcp_tokens`,
`chat_connections`, `ExternalMCPProxy.client_credentials` / `user_authorization`

Per-user access is delegated OAuth (`auth_mode: user_oauth`), per the MCP
authorization specification. The gateway holds the MCP servers and the user's
upstream grants; Seizu is an ordinary OAuth client that follows the gateway's
401 to RFC 9728 and RFC 8414 metadata, runs code + PKCE once per user and
gateway resource with offline access, stores the grant in the vault (STO-015),
and sends that user's own token on every call, interactive or detached. Tokens
may be gateway-issued (Pomerium, ToolHive, Obot) or IdP-issued and
gateway-validated (ContextForge, agentgateway). `bearer` + `token_env` still
serves shared tokens; `header_delegation` and `m2m_jwt` with target headers
remain for gateways that implement assertion.

**Why:** identity assertion asks the gateway to take Seizu's word for the user —
impersonation — and every open-source gateway evaluated lacks it or does it
unsafely: ContextForge kept the bearer owner's authority, trusted headers only
with auth disabled and failed CSRF on header-only requests; Pomerium and
ToolHive act for a user only with that user's token (or Enterprise-only service
accounts); agentgateway holds no grants. Delegated OAuth inverts the trust: the
user consents, and compromising Seizu exposes revocable refresh tokens of
connected users rather than the power to act as anyone (Pomerium also binds them
to the client secret). Unlike AGT-048's rejected grant copy, the grant here is
the user's own authorization. Workers read the vault and never hold a browser
bearer (AGT-008).

- **Grants key on the protected resource.** Pomerium Core v0.34.2 gives each route its own issuer, so a grant per route; ContextForge's IdP token covers the gateway. Pomerium needs `mcp_dynamic_client_registration` (its client-ID metadata documents are fetched only from public HTTPS).
- **Rotation:** gateways rotate on every use and some revoke a grant on reuse, so one process refreshes at a time (AGT-060).
- **Service tokens** (from AGT-048): M2M credentials are acquired and renewed in memory, coalesced per configuration; a rejection invalidates only that token; calls are never replayed for renewal. A service 401 is an administrator problem; 403 is a permission denial.
- **Recovery is standard URL elicitation** (`elicitation/create`, `-32042`, 2026-07-28 `InputRequiredResult`), with the SDK's capability builder narrowed to URL-only. Status is the generic `interaction_required` (URL elicitation may be payment, not consent). Detached runs never accept or continue it; recovery is manual on Chat Connections, gated by `chat:use`, and nothing is replayed.
- **Recovery URLs** are bounded, restricted to the operator-configured account page's origin, revalidated on read, shown with the gateway's plain-text explanation and host, and kept out of model diagnostics. Connection observations persist across restarts (STO-013).

**Don't:** send a user-identity header in place of the user's token; fall back
to a shared or service credential when a grant is missing or revoked; replay a
tool call after recovery; or let a grant leave the vault for logs, model context
or the sandbox.

<a id="agt-060"></a>

## AGT-060 — The connect callback trusts only its own browser and issuer, and one process refreshes a grant at a time

**Applies to:** `reporting/services/external_mcp_oauth.py`,
`reporting/routes/chat_connections.py`, `external_mcp._session`

### Connecting

- **The callback requires the initiating browser.** OAuth state, PKCE verifier, user and gateway live in an encrypted, path-scoped `seizu_mcp_connect` cookie. State keyed server-side alone allows a linking attack: the attacker starts a connection, the victim authorizes, and the grant lands under the attacker's user.
- **The redirect URI is configured** (`MCP_EXTERNAL_OAUTH_REDIRECT_URI`, required), never derived from `Host`: a review reproduced the linking attack around the cookie by connecting with an attacker-controlled host. The cookie's path comes from it, so prefix mounts work.
- **The return page is sealed in the cookie** (`return_to`, same-origin under `/app/`), re-checked by the callback, never read from the callback's query — the one request an attacker can shape. Failures return to Chat Connections, which explains each `connect_error`.
- **`iss` must match (RFC 9207)**, and is required where the server advertises it; PKCE does not stop mix-up, and a mismatch was being accepted.
- **Discovery is pinned to the proxy:** protected-resource metadata and its resource on the proxy's origin, authorization-server metadata naming exactly the issuer fetched (RFC 8414 §3.3). The token endpoint is stored inside the grant's ciphertext rather than re-discovered.
- **A pre-registered client names its issuer** (`oauth.issuer` with `oauth.client_id`): self-consistent metadata from a compromised gateway otherwise received the configured secret, as a review reproduced. Dynamic registrations are already looked up by issuer (STO-016).
- **S256 must be advertised** (absent methods means no PKCE), and **a grant without a refresh token is refused** at connect, where the user can still fix it, rather than failing every detached run an hour later.

### Refreshing

A token within a minute of expiry is refreshed. Only the holder of the grant's
refresh claim (STO-015) spends its refresh token; others wait, reloading, and
in-process callers queue on a lock first. The holder reloads after claiming and
finishes within a deadline shorter than the lease. The write is conditional on
the revision read. A refused write is authoritative — the new token is returned
only once stored — and the current grant decides: none means disconnected (the
call fails); a different refresh token means a reconnect (use it, refreshing
under a fresh claim); the same one means only the access token was cleared, so
the rotation is written again. `invalid_grant` means revoked only if a reload
shows no fresher grant.

**Why the claim:** against Pomerium v0.34.2 two simultaneous refreshes both
succeeded, but a review reproduced the other ordering — the loser's
`invalid_grant` arriving before the winner committed, reporting a live user
disconnected — and a reuse-detecting gateway may revoke the winner. A
per-process lock does nothing across web and worker processes. Returning a
refreshed token after a refused write handed out a token from a replaced grant;
discarding it always strands a grant whose old refresh token is already spent.

**A user-token 401 is `authorization_required`**, never a service failure: it
drops the stored access token and is not retried (AGT-059).

### Interoperability

- **Basic client auth form-encodes per RFC 6749 §2.3.1** unless a proxy sets `oauth.client_secret_basic_encoding: "unencoded"`: Pomerium compares the header raw and rejected `+`/`/`, while decoding servers (Authlib) would mangle a raw `%2F`. The dev proxies set it.
- **From the MCP SDK:** auth models, discovery order, the `WWW-Authenticate` parser, PKCE and the registration check. Not `OAuthClientProvider`: it replays after authorizing and has no browser binding, vault or claim. Issuers are compared as written, not as the SDK's URL type renders them.
- **Disconnect deletes whatever revocation answers.** Pomerium v0.34.2 advertises `/.pomerium/mcp/revoke` but answers 405; keeping a grant the user removed is worse.
- **Response bodies are size-limited while streaming** (256 KiB). **`MCP_EXTERNAL_CA_FILE` adds to the system trust store**; `SSL_CERT_FILE` would replace it for every outbound call.
- **Pomerium in front of a rotating IdP:** two routes connected in one sign-in share the IdP refresh token, and Authentik's default threshold (`seconds=0`) revoked it at the first route's refresh. A seven-day threshold (365-day lifetime) fixed it; the install guide tells operators to configure the IdP.

**Don't:** complete a callback without the initiating cookie; accept metadata
from another origin or issuer; store a grant without a refresh token; derive the
redirect URI or post-connect destination from a request, or leave `/app/`;
accept a differing or missing promised `iss`; send a pre-registered secret to
another issuer; spend a refresh token without the claim; overwrite a grant
unconditionally; return a refreshed token whose write was refused; or treat a
user-token 401 as a service failure or retry after it.

<a id="agt-063"></a>

## AGT-063 — Keep HTTP connections alive between MCP requests

**Applies to:** `gunicorn.conf`, MCP Streamable HTTP clients

Gunicorn uses a five-second keep-alive with `UvicornWorker`. Legacy MCP clients
initialize normally, independent of the modern-protocol and form-elicitation
gates.

**Why:** with `keepalive = 0`, Codex 0.153.4 received the legacy `initialize`
response and then failed every `notifications/initialized` on a closed
transport; separate curl requests (200, 202) hid it. With keep-alive 5 it listed
all 105 tools under both `2025-06-18` and `2026-07-28`. In-process ASGI tests do
not exercise TCP reuse.

**Don't:** disable keep-alive to make MCP stateless; protocol session state and
connection reuse are independent.
