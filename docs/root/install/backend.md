# Backend Installation & Configuration

## Demo/Quickstart/Development

If you're just wanting to quickly evaluate or demo Seizu, please see the [quickstart documentation](quickstart.md).

## Installation on Kubernetes (Helm)

For Kubernetes deployments, use the Helm charts at
[`mappedsky/mappedsky-helm-charts`](https://github.com/mappedsky/mappedsky-helm-charts).
They deploy the web/API process and, optionally, the Temporal and Cartography
workers, mapping the settings below to structured values. See
[Kubernetes (Helm)](helm.md).

## Installation using docker image

```bash
# first setup your environment in an env file, according to the configuration instructions
docker pull ghcr.io/mappedsky/seizu:latest
docker run --env-file <your-env-file> ghcr.io/mappedsky/seizu:latest
```

## Installation using Python packages

Seizu also publishes Python wheels for environments where running without Docker is useful.

The `seizu` package includes the FastAPI backend, Temporal workflow worker, CLI, shared schema models, and the generated frontend bundle. The packaged frontend includes the full Vite build output: `index.html`, JavaScript, CSS, manifest, favicon, and any other files emitted into `build/` at release time.

```bash
python -m venv .venv
. .venv/bin/activate
pip install seizu

# Web/API process
seizu-server

# Workflow scheduler and worker, usually run as a separate process
seizu-temporal-worker
```

The separately published `seizu-cli` package installs only the CLI and shared schema code:

```bash
pip install seizu-cli
seizu --api-url https://seizu.example.com reports list
```

See the [CLI documentation](cli.md) for authentication, configuration, seed/export, and common command examples.

## Backend configuration

### Basic configuration

When using the docker image, the defaults should be sufficient for basic configuration.

* ``DEBUG``: Whether or not seizu is run in debug mode. This should never be set outside of development; default: ``False``
* ``HOST``: IP address to listen on; default: ``0.0.0.0``
* ``PORT``: Port to listen on; default: ``8080``
* ``STATIC_FOLDER``: location of the React app build directory. In the Docker image this is ``/build``. In the Python wheel, Seizu defaults to the packaged frontend at ``reporting/static_dist``. Set this explicitly to serve a different build directory.

### Frontend configuration

seizu passes configuration to the frontend via a configuration endpoint.
Report and dashboard configurations are stored in PostgreSQL. Use ``seizu seed`` to populate the store from a YAML file.

### Neo4j configuration

* ``GRAPH_DB_ENGINE``: the graph database behind ``NEO4J_URI``, ``neo4j`` or ``arcadedb``; Seizu refuses to query a server that is the other one. See [graph engines](graph-engines.md); default: ``neo4j``
* ``NEO4J_URI``: the URL to connect to neo4j; default: ``bolt://localhost:7687``
* ``NEO4J_USER``: the username to use to connect; default: ``None``
* ``NEO4J_PASSWORD``: the password to use to connect; default: ``None``
* ``NEO4J_MAX_CONNECTION_LIFETIME``: maximum duration in seconds a driver will keep a connection before removing it from its pool; default: ``3600``
* ``NEO4J_LIVENESS_CHECK_TIMEOUT``: seconds a pooled connection may sit idle before the driver checks it is still open before using it, so a connection closed while idle (by the server, a proxy or a firewall) is replaced instead of failing a query; ``0`` checks before every use, a negative value never checks; default: ``60``
* ``NEO4J_NOTIFICATIONS_MIN_SEVERITY``: minimum severity for Neo4j query notifications logged by the driver (``WARNING``, ``INFORMATION``, ``OFF``). Set to ``OFF`` to suppress schema warnings when the database is not fully populated; default: ``WARNING``
* ``GRAPH_SCHEMA_CACHE_TTL_SECONDS``: how long the introspected graph schema (labels, relationship types, property keys, indexes) is cached process-wide. The schema is graph-wide rather than per-user, so one cache serves the schema route, the ``graph__schema`` tool, MCP and the sandbox sub-agent; agents re-introspect constantly, so this turns a per-call cost into a per-TTL one. Lower it if a sync must make new labels visible immediately; ``0`` disables caching; default: ``300``
* ``QUERY_VALIDATOR_ALLOWED_PROCEDURES``: comma-separated list of extra procedures the Cypher validator permits in addition to Seizu's built-in read-only schema procedures for the configured engine. Entries are normalized lowercase and may be exact names such as ``apoc.meta.stats`` or namespace prefixes ending in a dot such as ``apoc.`` or ``gds.``. This setting only permits ``CALL`` procedure invocations; dangerous function namespaces such as ``apoc.cypher.*`` and ``gds.*`` remain blocked. Empty by default.

### Report storage configuration

* ``REPORT_QUERY_SIGNING_SECRET``: cryptographically random secret used to sign report-query capability tokens. Use at least 32 bytes of entropy, 64 bytes preferred. Encode it as hex or base64, store it in a secret manager or deployment env var, and keep it stable across restarts so existing report tokens remain valid until they expire. If you use hex, 32 bytes becomes 64 characters and 64 bytes becomes 128 characters; if you use base64, 32 bytes is typically 44 characters with padding. Rotate it if exposed; rotation invalidates outstanding report tokens.

### PostgreSQL configuration

* ``SQL_DATABASE_URL``: PostgreSQL URL without credentials. Credential-bearing URLs remain supported for backward compatibility. Example:

  * ``postgresql://host:5432/seizu``

  default: ``""``
* ``SQL_DATABASE_USER``: optional username overlaid on ``SQL_DATABASE_URL``; default: ``""``
* ``SQL_DATABASE_PASSWORD``: optional password overlaid on ``SQL_DATABASE_URL``; default: ``""``. Store this value in a secret manager independently of the non-secret URL.

Seizu creates and upgrades its own tables at startup. Search indexes are
built after startup, in the background, with ``CREATE INDEX CONCURRENTLY``,
which blocks no reads or writes, so an upgrade needs no maintenance window for
them. One web worker does the work while the others serve; until it finishes,
searches scan instead, and records saved before the upgrade are not found by
search until their search text has been filled in, which takes seconds for
thousands of records. A step that fails, or waits over 30 seconds on a lock,
is logged and retried every ten minutes until it succeeds.

Search autocomplete is faster on large deployments with the ``pg_trgm``
extension, which ships with PostgreSQL. Seizu installs it at startup when its
database user may (the database owner, or any user with ``CREATE`` on the
database, on PostgreSQL 13 or later). When it can't, autocomplete still works by
scanning names, and the log says so at startup. To add it later, run this in
Seizu's database and restart Seizu, which then creates the indexes:

```sql
CREATE EXTENSION pg_trgm;
```

Some platforms need a step first: on Red Hat-family systems install the
``postgresql-contrib`` package, and on Azure Database for PostgreSQL add
``PG_TRGM`` to the server's ``azure.extensions`` parameter.

### Chat checkpoint storage

LangGraph chat history uses PostgreSQL. Keep it in a dedicated database so its
migrations, retention, permissions, backups, and deletion can be managed
independently from application records.

* ``CHAT_CHECKPOINT_CREATE_TABLE``: create or migrate the configured checkpoint tables during startup; default: ``false``

* ``CHAT_CHECKPOINT_DATABASE_URL``: checkpoint database URL without credentials. A dedicated database is recommended so checkpoint migrations, retention, backups, and deletion remain isolated from application tables. Credential-bearing URLs remain supported for backward compatibility. Example:

  * ``postgresql://host:5432/seizu-chat-checkpoints``

  default: ``SQL_DATABASE_URL``
* ``CHAT_CHECKPOINT_DATABASE_USER``: optional checkpoint username. Defaults to ``SQL_DATABASE_USER``.
* ``CHAT_CHECKPOINT_DATABASE_PASSWORD``: optional checkpoint password. Defaults to ``SQL_DATABASE_PASSWORD`` and can be managed as an independent secret.
* ``CHAT_CHECKPOINT_DATABASE_POOL_MIN_SIZE``: minimum async database connections per application process; default: ``1``
* ``CHAT_CHECKPOINT_DATABASE_POOL_MAX_SIZE``: maximum async database connections per application process; default: ``10``

Compose starts PostgreSQL by default and idempotently creates a dedicated
``seizu-chat-checkpoints`` database before starting Seizu.

Upgrade procedures and breaking data migrations live in the dedicated
[upgrade guide](upgrading.md). Read every procedure between the currently
deployed and target versions before changing a production deployment.

### Auth configuration

#### OIDC / JWT configuration

seizu validates JWTs using `PyJWKClient` against any standard OIDC JWKS endpoint. Set ``JWKS_URL`` to your provider's JWKS JSON endpoint and configure the frontend OIDC settings so the browser can complete the PKCE flow.

* ``JWKS_URL``: JWKS JSON endpoint used to validate JWTs (e.g. ``https://idp.example.com/application/o/seizu/jwks/``); default: ``""``
* ``JWT_HEADER_NAME``: request header carrying the token; default: ``Authorization``
* ``JWT_EMAIL_CLAIM``: optional JWT claim for the user's email address; default: ``email``
* ``JWT_USERNAME_CLAIM``: optional JWT claim for the user's preferred username; default: ``preferred_username``
* ``JWT_ISSUER``: optional issuer to validate in the JWT; default: ``""`` (skips issuer validation)
* ``JWT_AUDIENCE``: optional audience to validate; must match the OIDC client ID when using providers (like Authentik) that always set ``aud``; default: ``""``
* ``ALLOWED_JWT_ALGORITHMS``: comma-separated list of allowed JWT signing algorithms; default: ``RS256,ES256,ES512``
* ``OIDC_AUTHORITY``: OIDC provider base URL; passed to the frontend via ``GET /api/v1/config`` and also added to the ``connect-src`` Content-Security-Policy directive so the browser can reach the discovery document and token endpoint; default: ``""``
* ``OIDC_INTERNAL_AUTHORITY``: authority the *server* uses to fetch discovery and call the token endpoint, for deployments where the public ``OIDC_AUTHORITY`` hostname is not reachable from the backend. Both hostnames must present the same ``issuer`` — see "Split internal and external OIDC hostnames" in the security guidance; default: ``""`` (falls back to ``OIDC_AUTHORITY``)
* ``OIDC_REQUIRE_CONSISTENT_ISSUER``: refuse to start when the internal and external authorities advertise different issuers, instead of logging the mismatch; default: ``False``
* ``OIDC_CLIENT_ID``: OIDC client ID; passed to the frontend; default: ``""``
* ``OIDC_REDIRECT_URI``: OIDC callback URL; passed to the frontend via ``GET /api/v1/config`` but **not used by the frontend** — the browser derives the redirect URI from ``window.location.origin`` so the PKCE callback always returns to the same origin that initiated the flow; default: ``""``
* ``OIDC_SCOPE``: OIDC scope; ``offline_access`` is required so the IDP issues a refresh token for the BFF flow; default: ``openid email offline_access``
* ``OIDC_AUTHORIZE_EXTRA_PARAMS``: comma-separated ``key=value`` pairs merged into the authorize request, for provider knobs the scope can't express. Google, for example, only issues a refresh token with ``access_type=offline,prompt=consent`` instead of the ``offline_access`` scope; default: ``""``
* ``OIDC_ENABLE_TOKEN_INTROSPECTION``: validate opaque (non-JWT) access tokens via RFC 7662 introspection when local JWT validation fails. Required for IDPs (such as Google) that issue opaque access tokens; pairs with a confidential client. The introspection response must include ``active: true``, the configured subject claim, and either an ``aud`` value or ``client_id`` matching Seizu's configured audience/client. If the response omits the issuer claim, Seizu uses the configured provider issuer from discovery. Email and preferred username are optional profile data; default: ``False``
* ``OIDC_INTROSPECTION_ENDPOINT_AUTH_METHOD``: Authlib client-auth method for the introspection endpoint; default: the value of ``OIDC_TOKEN_ENDPOINT_AUTH_METHOD``
* ``OIDC_DISCOVERY_CACHE_TTL_SECONDS``: how long to cache the OIDC discovery document before re-fetching, bounding endpoint/JWKS staleness without a restart; default: ``3600``
* ``OIDC_VALIDATE_ID_TOKEN``: validate the ID token from the BFF code exchange (signature via the discovery JWKS, audience, issuer, and the login nonce). Secure by default; disable only for non-conformant providers; default: ``True``
* ``DEVELOPMENT_ONLY_REQUIRE_AUTH``: whether or not to require authentication. This option should only be changed in development; default: ``True``
* ``DEVELOPMENT_ONLY_AUTH_USER_EMAIL``: the email address of the fake user when authentication is disabled. This option should only be changed in development; default: ``testuser``

For browser sessions, Seizu stores the IDP refresh token and the ID token in an encrypted, HttpOnly session cookie. The ID token is kept so logout can send it back to the provider as ``id_token_hint`` for RP-initiated logout. Configure the OIDC provider to issue compact Seizu-specific ID tokens: include standard identity claims, optional display profile claims, and one Seizu role claim, but avoid all-groups, nested-groups, permissions arrays, or large profile/custom claims. Large ID tokens can exceed browser or proxy cookie limits and cause login, refresh, or logout failures. As a practical target, keep Seizu ID tokens below roughly 2 KB, especially when the provider issues long refresh tokens.

#### Security / cookie settings

* ``TALISMAN_FORCE_HTTPS``: redirect HTTP requests to HTTPS and enable HSTS. Set to ``False`` when running behind an SSL-terminating load balancer or in local development; default: ``True``

### RBAC configuration

Seizu uses Role-Based Access Control (RBAC) to restrict API and MCP access. Every authenticated request has a role resolved from the JWT, which maps to a set of granular permissions.

#### Built-in roles

| Role | Capabilities |
|------|-------------|
| **seizu-viewer** | Read reports and dashboard. No ad-hoc query console or query history access. |
| **seizu-editor** | All Viewer capabilities + create/edit/delete reports, set default dashboard |
| **seizu-admin** | All Editor capabilities + manage toolsets, tools, Agent Plugins, scheduled queries, and user-defined roles |

#### Role claim

Seizu reads the user's role from a single JWT claim set by the OIDC provider. Configure your provider to embed the role name (e.g. ``"seizu-admin"``) as a claim in every issued token. Most providers support this via property mappings or claim enrichment rules on group membership.

* ``RBAC_ROLE_CLAIM``: JWT claim name that holds the user's Seizu role; default: ``seizu_role``
* ``RBAC_DEFAULT_ROLE``: Role assigned when the JWT has no ``RBAC_ROLE_CLAIM``. Set to ``""`` to deny access to users without an explicit role claim. Valid values: ``"seizu-viewer"``, ``"seizu-editor"``, ``"seizu-admin"``, or any user-defined role name; default: ``"seizu-viewer"``

Prefer mapping provider groups to a single Seizu role claim instead of sending full group membership to Seizu. This keeps tokens small, avoids exposing unrelated group names to Seizu, and makes user-defined role resolution independent of provider-specific group naming.

If a user needs ad-hoc Cypher access, create a narrow custom role that includes `query:execute` and assign it only to trusted operators. Keep general report consumers on `seizu-viewer` so they can use signed report panels without console access.

**Authentik example** — create a Property Mapping with expression:

```python
seizu_group_role_map = {
    "seizu-admins": "seizu-admin",
    "seizu-editors": "seizu-editor",
}
for group in request.user.groups.all():
    if group.name in seizu_group_role_map:
        return seizu_group_role_map[group.name]
return "seizu-viewer"
```

Bind the mapping to the Seizu OAuth2 provider as a custom token property mapping with scope ``openid``.

#### User-defined roles

Admins can create and update custom roles with arbitrary permission subsets in the UI, via the API (``POST /api/v1/roles`` and ``PUT /api/v1/roles/<id>``), or through the MCP built-in role tools (for example, ``roles__create`` and ``roles__update``). When a JWT contains a user-defined role name in ``RBAC_ROLE_CLAIM``, Seizu does a single database lookup to resolve its permissions. Built-in role resolution requires no database I/O.

### MCP server

Seizu exposes a [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server at ``/api/v1/mcp``, allowing LLM agents such as Claude to query the Neo4j graph database using user-defined tools and a set of built-in management tools.

* ``MCP_ENABLED``: Enable or disable the MCP server endpoint. Set to ``False`` to turn off the endpoint entirely; default: ``True``
* ``MCP_ENABLED_BUILTINS``: Controls which built-in tool groups are exposed. User-defined toolsets are always available regardless of this setting. Three modes:

  * Unset or empty (default) — all built-in groups are enabled.
  * ``none`` — all built-in groups are disabled; only user-defined toolsets are visible.
  * Comma-separated list (e.g. ``graph,reports``) — only the listed groups are enabled.

  Known groups: ``agent``, ``graph``, ``plugins``, ``reports``, ``roles``, ``sandbox``, ``scheduled_queries``, ``spaces``, ``toolsets``, ``workflows``.

  ``agent`` and ``sandbox`` are for chat only, never exposed over MCP. A list without ``sandbox`` also keeps it from chat: include it if chat should use the sandbox.

* ``MCP_GRAPH_QUERY_REJECT_UNINDEXED``: Reject risky ``graph__query`` execution
  plans before running them and return the retained ``EXPLAIN`` plan; default:
  ``True``. This applies only to the generic MCP query tool, not REST queries or
  Cypher-backed toolset tools.
* ``MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS``: When a plan contains a
  non-index scan, reject it if any operator exceeds this estimated row count;
  default: ``100000``. A scan counts the rows it reads, counted from its label
  where the engine gives no estimate. Set to ``0`` to reject every non-index
  scan, or disable ``MCP_GRAPH_QUERY_REJECT_UNINDEXED`` to permit them.
* ``MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS``: When ``graph__query`` rejects a
  cartesian product (disconnected patterns in one query); default: ``size``.

  * ``size`` — when the product of the non-index scans feeding it exceeds
    ``MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS``. An index lookup counts as
    one row, so joining two lookups is allowed.
  * ``reject`` — every cartesian product, however small.
  * ``allow`` — never for a cartesian product. Its warning is still returned.

  Under every policy, the rows a product passes up the plan are judged by this
  setting, not by ``MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS``.
* ``MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS``: ArcadeDB only; default: ``True``.
  ArcadeDB's plan leaves out the index lookups of queries its optimizer does not
  plan. When true, ``graph__query`` treats such a step as an index lookup if the
  query matches that node on every property of an index of its label, in its
  property map or in its ``WHERE`` equalities, to values ArcadeDB can look up
  (``n.key = n.other`` or ``n.key = rand()`` reads every node), everywhere it
  gives that variable that label; when false, it treats the step as a scan of
  the whole label.
* ``MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS``: ArcadeDB only; default: ``True``.
  ArcadeDB's plan sizes a scan by its whole label even when a ``LIMIT`` stops it
  early. When true, such a scan counts as its ``SKIP`` plus ``LIMIT`` rows, if it has no
  filter or property map and only plain projections come between it and a
  literal ``LIMIT``. A filter, expansion, ``ORDER BY``, aggregation, ``DISTINCT``
  or ``UNWIND`` before the ``LIMIT`` still sizes the scan in full, because those
  can read the whole label to find the rows. When false, every scan is sized
  by its whole label, so ``MATCH (n:Big) RETURN n LIMIT 5`` is refused on a
  large label.

* ``MCP_EXTERNAL_ENABLED``: Enables external MCP discovery and invocation;
  default: ``False``. In local development, use ``make external_mcp_enable`` or
  ``make external_mcp_disable`` so ``make up`` also selects the optional Compose
  profile.
* ``MCP_EXTERNAL_PROXIES``: JSON array of identity-aware external MCP proxy
  definitions used by the chat agent. The same value and referenced token
  environment variables must be provided to the Temporal worker. External
  servers support SSE and Streamable HTTP and are not re-exported through
  Seizu's MCP endpoint. See [External MCP proxies](external-mcp.md).
* ``MCP_EXTERNAL_CONFIRMATION_REQUIRED_TOOLS``: Comma-separated, fully
  namespaced external tool names that always require action confirmation,
  regardless of MCP annotations or the proxy fallback.

#### Connecting MCP clients

Point MCP clients at the backend endpoint directly:

```text
https://your-seizu-host/api/v1/mcp
```

For local development, this is usually:

```text
http://localhost:8080/api/v1/mcp
```

The frontend development server does not proxy MCP traffic, so do not use port ``3000`` for MCP clients. If Seizu is behind a reverse proxy or load balancer, use the public backend URL and set ``MCP_RESOURCE_URL`` to the same MCP endpoint so OAuth discovery metadata advertises the reachable URL.

##### Claude Code

Add Seizu as an HTTP MCP server:

```bash
claude mcp add --transport http --callback-port 8888 seizu https://your-seizu-host/api/v1/mcp
```

The fixed callback port is useful for OAuth because the redirect URI must be registered with the OIDC provider:

```text
http://localhost:8888/callback
```

For the development Authentik stack this callback is pre-configured. For other OIDC providers, add it to the client manually.

##### Codex

Add Seizu as a streamable HTTP MCP server:

```bash
codex mcp add seizu --url https://your-seizu-host/api/v1/mcp
```

This writes an entry like the following to ``~/.codex/config.toml``:

```toml
[mcp_servers.seizu]
url = "https://your-seizu-host/api/v1/mcp"
```

If Seizu requires OAuth and the MCP OAuth metadata endpoint is enabled, authenticate the configured server:

```bash
codex mcp login seizu
```

For token-based automation, configure Codex to read a bearer token from an environment variable:

```bash
codex mcp add seizu --url https://your-seizu-host/api/v1/mcp --bearer-token-env-var SEIZU_TOKEN
```

#### MCP OAuth metadata (optional)

When ``MCP_OAUTH_AUTHORIZATION_ENDPOINT`` and ``MCP_OAUTH_TOKEN_ENDPOINT`` are set, Seizu publishes an [RFC 8414](https://datatracker.ietf.org/doc/html/rfc8414) OAuth 2.0 Authorization Server Metadata document at ``/api/v1/mcp/.well-known/oauth-authorization-server``. MCP clients that support in-client authentication (e.g. Claude Desktop) can use this endpoint to discover the OIDC provider and authenticate users without a pre-issued token.

* ``MCP_OAUTH_AUTHORIZATION_ENDPOINT``: OIDC authorization endpoint URL; default: ``""`` (metadata endpoint disabled)
* ``MCP_OAUTH_TOKEN_ENDPOINT``: OIDC token endpoint URL; default: ``""`` (metadata endpoint disabled)
* ``MCP_OAUTH_ISSUER``: Issuer value for the metadata document. Defaults to ``JWT_ISSUER`` if unset; default: ``""``

### Sandbox

The sandbox lets the chat agent run Python code, execute shell commands, and read/write files in an isolated ephemeral sandbox. See the [sandbox documentation](sandbox.md) for architecture details, provider options, and development setup.

* ``SANDBOX_ENABLED``: Enable the ``sandbox__*`` chat tools; default: ``False``
* ``SANDBOX_API_KEY``: API key for the sandbox provider. Required for E2B cloud; leave empty for self-hosted deployments that use internal auth; default: ``""``
* ``SANDBOX_DOMAIN``: Sandbox service hostname. Empty → E2B cloud. Set to your cluster ingress hostname for self-hosted deployments (e.g. OpenKruise Agents); default: ``""``
* ``SANDBOX_ALLOW_INTERNET``: Allow sandboxes to make outbound internet connections. Off by default for a hardened posture; enable only when a task legitimately needs network access; default: ``False``
* ``SANDBOX_TIMEOUT_SECONDS``: Maximum wall-clock seconds for one Python or shell command; default: ``120``
* ``SANDBOX_MAX_OUTPUT_BYTES``: Largest tool result or command output shown to an agent; anything larger is saved to a file in the sandbox, up to ``SANDBOX_FILE_RESULT_MAX_ROWS`` and ``SANDBOX_FILE_RESULT_MAX_BYTES``, and cut if it cannot be saved. Applies to users with ``sandbox:delegate`` while chat has the sandbox tools; otherwise ``CHAT_TOOL_RESULT_MAX_ROWS`` and ``CHAT_TOOL_RESULT_MAX_BYTES`` cut the result. A lower ``CHAT_TOOL_RESULT_MAX_BYTES`` always applies; default: ``50000``
* ``SANDBOX_LLM_MODEL``: LiteLLM model ID for agents started with ``agent__delegate``. Empty → inherits the worker model, then ``CHAT_LLM_MODEL``; default: ``""``

### Workflows

* ``WORKFLOW_ACTIVITY_MODULES``: Comma-separated Python import locations for activities hosted by the Temporal worker; defaults to SQS, Slack, and StatsD. Code-defined workflows are top-level activity types registered in ``WORKFLOW_REGISTRY``, not activity modules.
* ``WORKFLOW_QUERY_MAX_ROWS``: The highest row limit a workflow activity can be saved with, except ``agent_chat``, whose limit has no maximum. Also the default for query activities. Set it on both the web app and the Temporal worker; default: ``200``.
* ``WORKFLOW_RESULT_MAX_BYTES``: Maximum serialized bytes retained for an activity output or forwarded input. List values are truncated at a complete-row boundary; oversized scalar/object outputs fail the activity; default: ``1000000``.
* ``WORKFLOW_WATCH_POLL_SECONDS``: Temporal watch-schedule polling interval; default: ``20``.
* ``WORKFLOW_RECONCILE_SECONDS``: How often stored desired state is reconciled to Temporal Schedules; default: ``30``.
* ``SCHEDULED_QUERY_MODULES``: Deprecated compatibility fallback for ``WORKFLOW_ACTIVITY_MODULES``.

### StatsD configuration

The ``statsd`` scheduled query action module sends numeric query results to a StatsD server.
Note that the StatsD support uses DogStatsD tag extensions, so your StatsD server must also support tags (e.g. Telegraf with ``datadog_extensions = true``).

* ``STATSD_HOST``: The hostname of the StatsD server; default: ``None`` (module logs a warning and skips when unset)
* ``STATSD_PORT``: The port of the StatsD server; default: ``8125``
* ``STATSD_CONSTANT_TAGS``: A comma-separated list of ``tag_name:tag_value`` tags attached to every metric; default: ``None``

### Logging configuration

seizu ships with a sane json structured logging configuration, and good defaults, but you can override them via a config file.
Note that this setting is for the workers.
You'll also need to change gunicorn's logging configuration file setting to change the web process.

* ``LOG_CONFIG_FILE``: Location of the logging configuration file. In the Docker image this defaults to ``/home/seizu/seizu/logging.conf``. In the Python wheel, Seizu defaults to the packaged ``reporting/logging.conf``.
