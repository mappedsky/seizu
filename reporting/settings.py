import os
import re
from enum import StrEnum
from importlib import resources

from cartography_sync.registry import parse_enabled_modules
from reporting.schema.external_mcp import parse_external_mcp_proxies
from reporting.utils.settings import bool_env, float_env, int_env, list_env, str_env

_DEFAULT_SANDBOX_CORE_TOOLS = ["graph__query", "graph__schema", "graph__validate_query", "graph__explain"]


class ExternalPluginURLMatchMode(StrEnum):
    """How Agent Plugin MCP declarations bind to external MCP proxies."""

    STRICT = "strict"
    LAX = "lax"
    NONE = "none"


def _external_plugin_url_match_mode_from_env() -> ExternalPluginURLMatchMode:
    raw = str_env("MCP_EXTERNAL_PLUGIN_URL_MATCH_MODE", ExternalPluginURLMatchMode.NONE.value)
    try:
        return ExternalPluginURLMatchMode(raw)
    except ValueError as exc:
        choices = ", ".join(mode.value for mode in ExternalPluginURLMatchMode)
        raise RuntimeError(f"MCP_EXTERNAL_PLUGIN_URL_MATCH_MODE must be one of: {choices}") from exc


class CartesianProductPolicy(StrEnum):
    """When graph__query refuses a plan with a cartesian product (MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS)."""

    REJECT = "reject"
    SIZE = "size"
    ALLOW = "allow"


def _cartesian_product_policy_from_env() -> CartesianProductPolicy:
    raw = str_env("MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS", CartesianProductPolicy.SIZE.value)
    try:
        return CartesianProductPolicy(raw)
    except ValueError as exc:
        choices = ", ".join(policy.value for policy in CartesianProductPolicy)
        raise RuntimeError(f"MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS must be one of: {choices}") from exc


def _core_tools_from_env() -> list[str]:
    """``SANDBOX_CORE_TOOLS``, where *set but empty* means an empty list.

    Not ``list_env``: that treats an empty value as absent and hands back the
    default, so ``SANDBOX_CORE_TOOLS=`` — the documented way to bind nothing —
    silently kept all four graph tools. Caught by the harness's read-back check
    rather than by review.

    Deliberately not fixed inside ``list_env``: ``ALLOWED_JWT_ALGORITHMS`` also
    carries a non-empty default, and letting a stray empty assignment empty
    *that* is a security change, not a convenience.
    """
    raw = os.environ.get("SANDBOX_CORE_TOOLS")
    if raw is None:
        return list(_DEFAULT_SANDBOX_CORE_TOOLS)
    return [name.strip() for name in raw.split(",") if name.strip()]


def _parse_kv_pairs(items: list[str]) -> dict[str, str]:
    """Parse a list of ``key=value`` strings into a dict.

    Used for env vars that carry a small map as a comma-separated list (e.g.
    ``OIDC_AUTHORIZE_EXTRA_PARAMS``). Entries without ``=`` or with an empty
    key are skipped. The value may contain ``=``; only the first is the
    separator.
    """
    result: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            continue
        key, _, value = item.partition("=")
        key = key.strip()
        if key:
            result[key] = value.strip()
    return result


def _default_static_folder() -> str:
    if resources.files("reporting").joinpath("static_dist", "index.html").is_file():
        return str(resources.files("reporting").joinpath("static_dist"))
    return "/build"


def _default_logging_config() -> str:
    packaged_config = resources.files("reporting").joinpath("logging.conf")
    if packaged_config.is_file():
        return str(packaged_config)
    return "/home/seizu/seizu/logging.conf"


# Whether or not reporting is run in debug mode. Never run reporting in debug
# mode outside of development!
DEBUG = bool_env("DEBUG", False)
# The host the ASGI app should use.
HOST = str_env("HOST", "0.0.0.0")
# The port the ASGI app should use.
PORT = int_env("PORT", 8080)
# The location of the react app build directory
STATIC_FOLDER = str_env("STATIC_FOLDER", _default_static_folder())

# The hostname of the statsd server (used by the statsd scheduled query action module)
STATSD_HOST = str_env("STATSD_HOST")
# The port of the statsd server
STATSD_PORT = int_env("STATSD_PORT", 8125)
# A comma separated list of tag_name:tag_value tags to apply to every stat
STATSD_CONSTANT_TAGS = list_env("STATSD_CONSTANT_TAGS")

# The location of the logging configuration file
LOG_CONFIG_FILE = str_env(
    "LOG_CONFIG_FILE",
    _default_logging_config(),
)

# Standard JWKS endpoint used to validate JWTs. Must be a JSON endpoint returning a
# {"keys": [...]} JWK Set. Works with any standard OIDC provider.
# Example: https://authentik.example.com/application/o/myapp/jwks/
# Example: https://cognito-idp.{region}.amazonaws.com/{userPoolId}/.well-known/jwks.json
JWKS_URL = str_env("JWKS_URL", "")
# Algorithms we allow for JWT signing
ALLOWED_JWT_ALGORITHMS = list_env("ALLOWED_JWT_ALGORITHMS", ["RS256", "ES256", "ES512"])
# The request header from which the JWT is read.
# Use "Authorization" (default) for standard Bearer token auth (e.g. OIDC PKCE).
# Use "x-amzn-oidc-data" for backwards compatibility with AWS ALB OIDC headers.
JWT_HEADER_NAME = str_env("JWT_HEADER_NAME", "Authorization")
# Optional JWT claim that contains the user's email address.
JWT_EMAIL_CLAIM = str_env("JWT_EMAIL_CLAIM", "email")
# Optional JWT claim that contains the user's preferred username.
JWT_USERNAME_CLAIM = str_env("JWT_USERNAME_CLAIM", "preferred_username")
# The JWT claim that contains the user's subject identifier.
# The OIDC standard claim is "sub" and it should not be changed in most cases.
JWT_SUB_CLAIM = str_env("JWT_SUB_CLAIM", "sub")
# The JWT claim that contains the token issuer.
# The OIDC standard claim is "iss" and it should not be changed in most cases.
JWT_ISS_CLAIM = str_env("JWT_ISS_CLAIM", "iss")
# Optional issuer to validate in the JWT. Leave empty to skip issuer validation.
JWT_ISSUER = str_env("JWT_ISSUER", "")
# Optional audience to validate in the JWT. Leave empty to skip audience validation.
JWT_AUDIENCE = str_env("JWT_AUDIENCE", "")
# OIDC configuration surfaced to the frontend via GET /api/v1/config.
# When DEVELOPMENT_ONLY_REQUIRE_AUTH is True, these are included in the config
# response so the frontend can build its UserManager without build-time env vars.
OIDC_AUTHORITY = str_env("OIDC_AUTHORITY", "")
# Internal authority URL used by the server to fetch OIDC discovery documents.
# In most deployments this equals OIDC_AUTHORITY. Set this when the server
# cannot reach the public OIDC_AUTHORITY hostname (e.g. docker dev environments
# with split internal/external hostnames). Defaults to OIDC_AUTHORITY when unset.
#
# Both hostnames must present the SAME "issuer" value. Durable Seizu identity is
# (iss, sub), so an IDP that derives its issuer from the request host hands the
# same person two user records -- one per authentication path -- and everything
# owner-scoped (private reports, query history, chat threads, scheduled chats,
# action confirmations) silently diverges between them. Seizu compares the two
# discovery documents at startup and logs the mismatch; see AUTH-001 in
# docs/root/dev/decisions/authentication.md.
OIDC_INTERNAL_AUTHORITY = str_env("OIDC_INTERNAL_AUTHORITY", "")
# Make that startup issuer comparison fatal instead of advisory: refuse to start
# when the internal and external authorities advertise different issuers. Off by
# default because the mismatch is only reachable with a split-hostname
# deployment, and a loud log lets an existing one keep running while it is fixed.
OIDC_REQUIRE_CONSISTENT_ISSUER = bool_env("OIDC_REQUIRE_CONSISTENT_ISSUER", False)
OIDC_CLIENT_ID = str_env("OIDC_CLIENT_ID", "")
OIDC_CLIENT_SECRET = str_env("OIDC_CLIENT_SECRET", "")
OIDC_TOKEN_ENDPOINT_AUTH_METHOD = str_env("OIDC_TOKEN_ENDPOINT_AUTH_METHOD", "none")
OIDC_REVOCATION_ENDPOINT_AUTH_METHOD = str_env(
    "OIDC_REVOCATION_ENDPOINT_AUTH_METHOD",
    OIDC_TOKEN_ENDPOINT_AUTH_METHOD,
)
OIDC_REDIRECT_URI = str_env("OIDC_REDIRECT_URI", "")
# Default includes offline_access so the BFF gets a refresh_token and can
# renew silently via direct POST to the token endpoint.
OIDC_SCOPE = str_env("OIDC_SCOPE", "openid email offline_access")
# Extra query parameters appended to the OIDC authorization request, as a
# comma-separated list of key=value pairs. Use for provider-specific knobs
# that the standard scope can't express. The canonical example is Google,
# which issues a refresh token only when the authorize request carries
# "access_type=offline" (and "prompt=consent" to re-issue one on repeat
# logins) rather than honoring the offline_access scope:
#   OIDC_AUTHORIZE_EXTRA_PARAMS="access_type=offline,prompt=consent"
OIDC_AUTHORIZE_EXTRA_PARAMS = _parse_kv_pairs(list_env("OIDC_AUTHORIZE_EXTRA_PARAMS", []))
# Enable RFC 7662 token introspection as a fallback when a Bearer token is
# not a verifiable JWT. Required for IDPs that issue opaque access tokens
# (e.g. Google, some Okta/Auth0 configurations without an API audience).
# Introspection authenticates to the IDP with the configured client
# credentials, so it generally pairs with a confidential client.
OIDC_ENABLE_TOKEN_INTROSPECTION = bool_env("OIDC_ENABLE_TOKEN_INTROSPECTION", False)
# Authlib client-auth method for the introspection endpoint. Defaults to the
# token-endpoint method (authlib uses that for introspection by default).
OIDC_INTROSPECTION_ENDPOINT_AUTH_METHOD = str_env(
    "OIDC_INTROSPECTION_ENDPOINT_AUTH_METHOD",
    OIDC_TOKEN_ENDPOINT_AUTH_METHOD,
)
# How long (seconds) to cache the IDP's OIDC discovery document before
# re-fetching. Endpoints rarely move, so a long TTL is fine; a non-infinite
# one means rotated endpoints/JWKS recover without a process restart.
OIDC_DISCOVERY_CACHE_TTL_SECONDS = int_env("OIDC_DISCOVERY_CACHE_TTL_SECONDS", 3600)
# Validate the OIDC ID token returned by the BFF code exchange (signature via
# the discovery JWKS, audience, issuer, and the login nonce). Secure by
# default; disable only for non-conformant providers whose ID token can't be
# verified server-side.
OIDC_VALIDATE_ID_TOKEN = bool_env("OIDC_VALIDATE_ID_TOKEN", True)

# Whether or not to require authentication.
# This option should only be changed in development.
DEVELOPMENT_ONLY_REQUIRE_AUTH = bool_env("DEVELOPMENT_ONLY_REQUIRE_AUTH", True)
# The email address of the fake user when authentication is disabled.
# This option should only be changed in development.
DEVELOPMENT_ONLY_AUTH_USER_EMAIL = str_env(
    "DEVELOPMENT_ONLY_AUTH_USER_EMAIL",
    "testuser",
)

# URI to connect to neo4j
NEO4J_URI = str_env("NEO4J_URI", "bolt://localhost:7687")

# Which graph database NEO4J_URI points at: `neo4j`, or `arcadedb` (ArcadeDB
# with its Bolt plugin). Seizu adapts its schema introspection, plan checks,
# procedure allowlist and graph sync schema to it, and refuses to query a
# server that identifies as the other engine. Graph sync's own connection
# (GRAPH_SYNC_NEO4J_URI) must be the same engine.
GRAPH_DB_ENGINE = str_env("GRAPH_DB_ENGINE", "neo4j")

# Minimum severity level for Neo4j query notifications logged by the driver.
# Valid values: WARNING (default), INFORMATION, OFF.
# Set to OFF to suppress schema warnings about missing labels/properties when
# the database is not fully populated (e.g. in development).
NEO4J_NOTIFICATIONS_MIN_SEVERITY = str_env("NEO4J_NOTIFICATIONS_MIN_SEVERITY", "WARNING")

# How long (seconds) to cache the introspected graph schema process-wide. The
# schema is graph-wide rather than per-user, so one cache serves the schema
# route, the graph__schema tool, the MCP server and the sandbox subagent. Agents
# re-introspect constantly — each sandbox delegation starts a fresh subagent
# with no memory — so this turns a per-call cost into a per-TTL one. Lower it if
# a sync adds labels that must appear immediately; 0 disables caching.
GRAPH_SCHEMA_CACHE_TTL_SECONDS = int_env("GRAPH_SCHEMA_CACHE_TTL_SECONDS", 300)

# Username to connect to neo4j
NEO4J_USER = str_env("NEO4J_USER")

# Password to use for neo4j connection
NEO4J_PASSWORD = str_env("NEO4J_PASSWORD")

# Maximum duration in seconds a driver will keep a connection before being
# removed from its connection pool.
NEO4J_MAX_CONNECTION_LIFETIME = int_env("NEO4J_MAX_CONNECTION_LIFETIME", 3600)

# Seconds a pooled connection may sit idle before the driver checks it is still
# open, with one round trip, before using it. A connection the server, a proxy
# or a firewall closed while idle is then replaced instead of failing the query.
# 0 checks before every use; a negative value never checks.
NEO4J_LIVENESS_CHECK_TIMEOUT = int_env("NEO4J_LIVENESS_CHECK_TIMEOUT", 60)

# Timeout in seconds for establishing a Neo4j TCP connection.
NEO4J_CONNECTION_TIMEOUT = int_env("NEO4J_CONNECTION_TIMEOUT", 10)

# Timeout in seconds for Neo4j query execution (server-side transaction timeout).
NEO4J_QUERY_TIMEOUT = int_env("NEO4J_QUERY_TIMEOUT", 30)

# Longest a report search may run in PostgreSQL, in seconds, before it is
# stopped and the caller told to narrow it. Bounds the work one broad query can
# cost the database. 0 disables the limit.
REPORT_SEARCH_TIMEOUT_SECONDS = float_env("REPORT_SEARCH_TIMEOUT_SECONDS", 5.0)

# Longest one autocomplete request may run in PostgreSQL, in seconds. Typing
# sends one after each pause, so keep it short: a suggestion that comes late is
# no use. 0 disables the limit.
SEARCH_SUGGEST_TIMEOUT_SECONDS = float_env("SEARCH_SUGGEST_TIMEOUT_SECONDS", 1.0)

# Graph sync: copy metadata of selected Seizu records (public reports, spaces)
# into Neo4j as Seizu*-labelled nodes, for joins with the rest of the graph. This
# switch only makes the feature available; each dataset stays off until an
# admin enables it on the Graph Sync page (graph_sync:write), and anything a
# dataset syncs becomes readable by everyone who can run Cypher against the
# graph. Needs a Temporal worker: syncing runs on a Temporal Schedule. Turning
# this off stops syncing but does not remove synced nodes -- disable each
# dataset first to purge them.
GRAPH_SYNC_ENABLED = bool_env("GRAPH_SYNC_ENABLED", False)
# Seconds between sync passes. Each pass drains the change outbox, so this is
# roughly how long an edit takes to reach the graph.
GRAPH_SYNC_INTERVAL_SECONDS = int_env("GRAPH_SYNC_INTERVAL_SECONDS", 30)
# Most outbox entries one pass handles; the rest wait for the next pass.
GRAPH_SYNC_BATCH_SIZE = int_env("GRAPH_SYNC_BATCH_SIZE", 200)
# Seconds between full reconciles of each enabled dataset, which repair any
# drift between the store and the graph (a wiped graph, a dropped change). A
# reconcile rewrites only records whose content changed, so it is cheap.
GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS = int_env("GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS", 3600)
# How many passes may fail on one change before it is dropped from the outbox
# and left to the next reconcile. Failures reaching Neo4j at all never count.
GRAPH_SYNC_MAX_ATTEMPTS = int_env("GRAPH_SYNC_MAX_ATTEMPTS", 5)
# The Neo4j identity graph sync writes as, needed only on the Temporal worker.
# Give it its own user with write access, so NEO4J_USER -- which runs the
# Cypher users and agents send -- can stay read-only. When the user is empty,
# graph sync falls back to NEO4J_USER/NEO4J_PASSWORD and logs a warning.
GRAPH_SYNC_NEO4J_URI = str_env("GRAPH_SYNC_NEO4J_URI")  # empty: NEO4J_URI
GRAPH_SYNC_NEO4J_USER = str_env("GRAPH_SYNC_NEO4J_USER")
GRAPH_SYNC_NEO4J_PASSWORD = str_env("GRAPH_SYNC_NEO4J_PASSWORD")
# Connect without credentials. Needed to reach a GRAPH_SYNC_NEO4J_URI other
# than NEO4J_URI without a GRAPH_SYNC_NEO4J_USER: the query credentials are
# never sent to a different server, and graph sync refuses to run instead.
GRAPH_SYNC_NEO4J_NO_AUTH = bool_env("GRAPH_SYNC_NEO4J_NO_AUTH", False)
# Whether graph sync creates its own constraints and indexes. Turn off when
# GRAPH_SYNC_NEO4J_USER has no schema privilege, and create them with another
# identity: `python -m reporting.commands.graph_sync_schema` prints them.
GRAPH_SYNC_MANAGE_SCHEMA = bool_env("GRAPH_SYNC_MANAGE_SCHEMA", True)

# Refuse graph__query calls whose plan is risky: when the graph database reports
# a performance warning, when a non-index scan participates in a plan whose
# estimated row count crosses the threshold below, or for a cartesian product
# as MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS says. The rejection returns the plan so
# an MCP caller can rewrite the query. This does not apply to REST queries or
# Cypher-backed toolset tools.
MCP_GRAPH_QUERY_REJECT_UNINDEXED = bool_env("MCP_GRAPH_QUERY_REJECT_UNINDEXED", True)
# A scan's size is the engine's estimate of the rows it reads, or a count of its
# label where the engine gives none. 0 rejects every non-index scan.
MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS = int_env("MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS", 100_000)
# When a cartesian product (disconnected patterns in one query) is refused:
#   size   -- (default) when the product of the non-index scans feeding it
#             exceeds MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS; an index
#             lookup counts as one row, so joining two lookups is allowed.
#   reject -- every cartesian product, however small.
#   allow  -- never for a cartesian product (its warning is still returned).
# Under every policy, the product's rows, and those of the steps above it that
# only pass them on, are judged here rather than by the row limit above.
MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS = _cartesian_product_policy_from_env()
# ArcadeDB only. Its fallback executor (for queries its optimizer does not plan)
# uses an index for a pattern's property map or an `=` filter on an indexed
# property, but prints the step as a scan of the label. When true, such a step
# is treated as an index lookup if the query matches that variable on every
# property of an index of its label, in its map or in its WHERE equalities, to
# values ArcadeDB can look up (not read from the node, rand(), a clock, a pattern
# or a subquery), everywhere it gives that variable that label. False treats every such step as
# a scan.
MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS = bool_env("MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS", True)
# ArcadeDB only. Its plan does not lower a scan's estimate for a LIMIT, though
# the scan stops once the LIMIT is met. When true (the default), a scan of one label (or of
# all nodes) with no filter and no property map counts as SKIP + LIMIT rows, if
# a literal LIMIT follows it with only plain projections between. A filter,
# expansion, ORDER BY, aggregation, DISTINCT or UNWIND before the LIMIT, or
# another pattern, leaves the scan sized in full. False sizes every scan in full.
MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS = bool_env("MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS", True)

# Procedures the Cypher query validator permits, in addition to the built-in
# read-only schema procedures allowed by default (db.labels, db.propertyKeys,
# db.schema.*, etc.). Each comma-separated entry is either an exact procedure
# name (e.g. "apoc.meta.stats") or a namespace prefix ending in a dot (e.g.
# "apoc." or "gds."). This only permits CALL procedure invocations; dangerous
# function namespaces such as `apoc.cypher.*` / `gds.*` remain blocked.
# Empty by default — only side-effect-free schema procedures are allowed.
# Note: write/schema/DBMS procedures stay blocked by the EXPLAIN read-only
# check regardless of this setting.
QUERY_VALIDATOR_ALLOWED_PROCEDURES = list_env("QUERY_VALIDATOR_ALLOWED_PROCEDURES", [])

# Shared secret used to sign report-query capability tokens.
# Required in normal authenticated deployments. Use a cryptographically random
# value with at least 32 bytes of entropy; 64 bytes is preferred. Encode as hex
# or base64, store it in a secret manager or env var, and keep it stable across
# restarts so report tokens remain valid until they expire. If you use hex,
# 32 bytes = 64 characters and 64 bytes = 128 characters. If you use base64,
# 32 bytes is typically 44 characters with padding. Rotate if exposed.
# In development auth-disabled mode, Seizu can fall back to an in-process
# default so local work still runs.
REPORT_QUERY_SIGNING_SECRET = str_env("REPORT_QUERY_SIGNING_SECRET", "")

# AES-256-GCM key used to encrypt the IDP refresh token stored in the
# browser session cookie. Must be exactly 32 bytes after base64 decoding.
# Generate with: python -c 'import base64,os;print(base64.b64encode(os.urandom(32)).decode())'
# Rotate if exposed; rotation invalidates all outstanding browser sessions
# (users will be forced to log in again).
SESSION_TOKEN_ENCRYPTION_KEY = str_env("SESSION_TOKEN_ENCRYPTION_KEY", "")

# AES-256-GCM keys that encrypt the token vault: each user's delegated OAuth
# grants for external MCP gateways, stored in PostgreSQL. Must be a different
# key from SESSION_TOKEN_ENCRYPTION_KEY, and must be given to both the web
# service and the Temporal worker (STO-015).
#
# Format: id:base64key[,id:base64key...]. The first entry encrypts; every entry
# decrypts. IDs are 1-64 characters of letters, digits, '.', '_' or '-'; each
# key is 32 random bytes, base64-encoded, generated as for
# SESSION_TOKEN_ENCRYPTION_KEY above. Example: 2026-11:<key>.
#
# Rotation: prepend a new key, keep the old ones until no stored grant uses
# them (each row records its key ID, and a grant is re-encrypted with the
# current key whenever it is rewritten; `python -m
# reporting.commands.reseal_vault` re-encrypts the rest), then drop the old
# entry. Not needed when DELEGATED_TOKEN_KMS_KEY_ID is set and nothing is left
# under it. Removing a
# key that grants still use makes those grants unreadable: their owners must
# reconnect. Empty: the vault is unavailable, and anything that reads or
# writes a grant fails with an error naming this setting.
DELEGATED_TOKEN_ENCRYPTION_KEYS = str_env("DELEGATED_TOKEN_ENCRYPTION_KEYS", "")

# AWS KMS in place of the local keys above, one setting per purpose. Each takes
# a key ID, key ARN, alias name (alias/...) or alias ARN of a symmetric
# encryption key. Every value is sealed under its own data key from KMS, so
# each encrypt and decrypt is one KMS call, checked by IAM and recorded in
# CloudTrail. KMS rotates the key's backing material itself; nothing here
# changes on rotation.
#
# Both may name the same key: every call carries the encryption context
# {"seizu:purpose": "session" | "delegated-token", "seizu:deployment":
# SEIZU_DEPLOYMENT_ID}, which key policies and IAM conditions can match to
# give the web service both purposes and the Temporal worker only
# "delegated-token" (see docs/root/install/kms.md). A grant without a
# kms:EncryptionContext:seizu:purpose condition opens every purpose.
#
# SESSION_TOKEN_KMS_KEY_ID replaces SESSION_TOKEN_ENCRYPTION_KEY; setting or
# changing it signs every browser out once. Web service only.
SESSION_TOKEN_KMS_KEY_ID = str_env("SESSION_TOKEN_KMS_KEY_ID", "")
# DELEGATED_TOKEN_KMS_KEY_ID encrypts new grants. While
# DELEGATED_TOKEN_ENCRYPTION_KEYS is also set, grants sealed under it still
# open, and each is re-sealed under KMS when next written; `python -m
# reporting.commands.reseal_vault` re-seals the rest so that setting can be
# removed. Web service and Temporal worker.
DELEGATED_TOKEN_KMS_KEY_ID = str_env("DELEGATED_TOKEN_KMS_KEY_ID", "")
# How long, in seconds, each process keeps a grant or client registration it
# opened or wrote under DELEGATED_TOKEN_KMS_KEY_ID, so loading an unchanged row
# again makes no KMS call. The row is still read on every load, so a refresh,
# reconnect or disconnect elsewhere takes effect at once; this only bounds how
# long an opened value stays in memory, and how long a process keeps working
# through a KMS outage on grants it already holds. 0 decrypts on every load.
# Unused without KMS.
DELEGATED_TOKEN_KMS_CACHE_SECONDS = int_env("DELEGATED_TOKEN_KMS_CACHE_SECONDS", 300)
# Most opened values one process keeps; the least recently used go first.
DELEGATED_TOKEN_KMS_CACHE_MAX_ENTRIES = int_env("DELEGATED_TOKEN_KMS_CACHE_MAX_ENTRIES", 1000)

# Region of the KMS keys above. Empty uses the AWS default chain
# (AWS_REGION / AWS_DEFAULT_REGION / config file). Credentials always come
# from the default chain unless the two emulator-only settings below are set.
ENCRYPTION_KMS_REGION = str_env("ENCRYPTION_KMS_REGION", "")
# Endpoint override for a local KMS emulator (e.g. http://kms:8080). Empty
# uses the AWS endpoint for the region.
ENCRYPTION_KMS_ENDPOINT_URL = str_env("ENCRYPTION_KMS_ENDPOINT_URL", "")
# CA bundle file used to verify ENCRYPTION_KMS_ENDPOINT_URL, applied to the KMS
# client only. Empty uses the system trust store.
ENCRYPTION_KMS_CA_BUNDLE = str_env("ENCRYPTION_KMS_CA_BUNDLE", "")
# Static credentials for an emulator that ignores them but still needs a signed
# request. Leave empty against real KMS, so the default credential chain
# (role, instance profile, SSO) is used.
ENCRYPTION_KMS_ACCESS_KEY_ID = str_env("ENCRYPTION_KMS_ACCESS_KEY_ID", "")
ENCRYPTION_KMS_SECRET_ACCESS_KEY = str_env("ENCRYPTION_KMS_SECRET_ACCESS_KEY", "")
# Connect and read timeout for each KMS call, in seconds. A login or token
# refresh waits on it, so keep it short; failed calls are retried up to
# three attempts in total.
ENCRYPTION_KMS_TIMEOUT_SECONDS = int_env("ENCRYPTION_KMS_TIMEOUT_SECONDS", 5)

# Name of the session cookie that carries the encrypted IDP refresh token.
SESSION_COOKIE_NAME = str_env("SESSION_COOKIE_NAME", "seizu_session")

# Lifetime of the session cookie, in seconds. The cookie is rolling: each
# successful /api/v1/auth/refresh re-issues it with this Max-Age reset,
# capped by the IDP refresh token's own absolute expiry (recorded in the
# cookie at login). Default: 18 hours.
SESSION_COOKIE_MAX_AGE_SECONDS = int_env("SESSION_COOKIE_MAX_AGE_SECONDS", 18 * 60 * 60)

# Whether to revoke the OIDC refresh token on logout in addition to clearing
# the session cookie. Set False for IDPs that don't advertise or support
# RFC 7009 revocation. Failures are caught and logged; the user's local
# logout still succeeds.
OIDC_REVOKE_REFRESH_TOKEN_ON_LOGOUT = bool_env("OIDC_REVOKE_REFRESH_TOKEN_ON_LOGOUT", True)

# Fallback absolute upper bound on the session, in seconds, used when the
# IDP's token response doesn't advertise ``refresh_expires_in``. Most IDPs
# do advertise it; Authentik's default refresh-token lifetime is 30 days,
# which we mirror here. This is the cap on rolling re-issues — the cookie
# never extends past iat + this many seconds without the IDP confirming.
OIDC_REFRESH_TOKEN_FALLBACK_TTL_SECONDS = int_env(
    "OIDC_REFRESH_TOKEN_FALLBACK_TTL_SECONDS",
    30 * 24 * 60 * 60,
)

# Legacy scheduler settings are retained as aliases for one compatibility
# release. Configurable workflows are executed and scheduled by Temporal.
ENABLE_SCHEDULED_QUERIES = bool_env("ENABLE_SCHEDULED_QUERIES", False)
SCHEDULED_QUERY_FREQUENCY = int_env("SCHEDULED_QUERY_FREQUENCY", 20)
_DEFAULT_WORKFLOW_ACTIVITY_MODULES = [
    "reporting.scheduled_query_modules.sqs",
    "reporting.scheduled_query_modules.slack",
    "reporting.scheduled_query_modules.statsd",
]
WORKFLOW_ACTIVITY_MODULES = list_env(
    "WORKFLOW_ACTIVITY_MODULES",
    list_env("SCHEDULED_QUERY_MODULES", _DEFAULT_WORKFLOW_ACTIVITY_MODULES),
)
SCHEDULED_QUERY_MODULES = WORKFLOW_ACTIVITY_MODULES
WORKFLOW_QUERY_MAX_ROWS = int_env("WORKFLOW_QUERY_MAX_ROWS", 200)
WORKFLOW_RESULT_MAX_BYTES = int_env("WORKFLOW_RESULT_MAX_BYTES", 1_000_000)
WORKFLOW_WATCH_POLL_SECONDS = int_env("WORKFLOW_WATCH_POLL_SECONDS", 20)
WORKFLOW_RECONCILE_SECONDS = int_env("WORKFLOW_RECONCILE_SECONDS", 30)
# NOTE: scheduled query module settings are defined within the modules themselves

# Whether the query console can generate a Cypher query from a plain-text
# question, using the chat assistant's model in a single call (no chat session
# is created). Gates POST /api/v1/query/generate and the console's Ask mode.
# Requires CHAT_ENABLED; callers need both query:execute and chat:use.
QUERY_GENERATION_ENABLED = bool_env("QUERY_GENERATION_ENABLED", True)
# Seconds one generation may take, the optional repair call included. Keep it
# under API_REQUEST_TIMEOUT, which otherwise answers 504 first. When too little
# of it is left for a repair, the first query is returned with its diagnostics.
QUERY_GENERATION_TIMEOUT_SECONDS = int_env("QUERY_GENERATION_TIMEOUT_SECONDS", 50)
# Model and reasoning effort for query generation when no model profile is
# enabled. With profiles, each profile's query console settings and the
# console's picker decide instead. An empty model uses
# CHAT_LLM_MODEL; an empty effort uses CHAT_LLM_REASONING_EFFORT. Effort is one
# of none/minimal/low/medium/high/xhigh and is ignored for models that do not
# reason; higher effort is slower and can exceed
# QUERY_GENERATION_TIMEOUT_SECONDS.
QUERY_GENERATION_MODEL = str_env("QUERY_GENERATION_MODEL", "")
QUERY_GENERATION_REASONING_EFFORT = str_env("QUERY_GENERATION_REASONING_EFFORT", "low")

# Whether scheduled chats (recurring headless agent runs managed from the chat
# UI) are enabled: gates the /api/v1/chat/schedules routes, the frontend UI,
# and the scheduled chats worker. Requires CHAT_ENABLED.
CHAT_SCHEDULES_ENABLED = bool_env("CHAT_SCHEDULES_ENABLED", True)
# Timeout in seconds for one scheduled headless agent session.
CHAT_SCHEDULE_TIMEOUT_SECONDS = int_env("CHAT_SCHEDULE_TIMEOUT_SECONDS", 600)

# Temporal server address (host:port of the frontend/gRPC endpoint), e.g.
# "temporal:7233" in docker compose.
TEMPORAL_ADDRESS = str_env("TEMPORAL_ADDRESS", "localhost:7233")
# Temporal namespace workflows run in. The start-dev server provides "default".
TEMPORAL_NAMESPACE = str_env("TEMPORAL_NAMESPACE", "default")
# Task queue the Seizu temporal worker polls and the scheduled query temporal
# action submits workflows to.
TEMPORAL_TASK_QUEUE = str_env("TEMPORAL_TASK_QUEUE", "seizu-workflows")
# Whether the temporal worker process (python -m reporting.temporal_worker)
# should run. Lets the same image/deployment disable the worker via env.
TEMPORAL_WORKER_ENABLED = bool_env("TEMPORAL_WORKER_ENABLED", True)
# Activity slots per worker process. This is the cluster-wide bound on
# distributed chat plan steps (AGT-018): per-turn limits stop one conversation
# from fanning out too wide, but only slots stop N conversations from doing it at
# once and saturating the provider, Neo4j, or the sandbox account. Temporal
# queues what does not fit rather than dropping it.
TEMPORAL_MAX_CONCURRENT_ACTIVITIES = int_env("TEMPORAL_MAX_CONCURRENT_ACTIVITIES", 100)
# Maximum number of scheduled query result rows forwarded into a workflow
# (Temporal payloads are capped at ~2MB; excess rows are dropped with a warning).
TEMPORAL_WORKFLOW_MAX_RESULT_ROWS = int_env("TEMPORAL_WORKFLOW_MAX_RESULT_ROWS", 200)
# Which registered code-defined Temporal workflows are available as top-level
# workflow activity types. Empty or unset → all registered workflows.
# Comma-separated names (e.g. "cve_repo_report") → only those. Unknown names
# are ignored. Disabled workflows don't appear as activity types in the
# workflow editor, and dispatch refuses them. Set this on both the web service
# (for the editor) and the temporal worker (for enforcement).
TEMPORAL_ENABLED_WORKFLOWS = list_env("TEMPORAL_ENABLED_WORKFLOWS", [])
# Per-activity timeout in seconds for AI chat sessions run by workflows.
TEMPORAL_CHAT_ACTIVITY_TIMEOUT_SECONDS = int_env("TEMPORAL_CHAT_ACTIVITY_TIMEOUT_SECONDS", 600)

# ---------------------------------------------------------------------------
# Cartography syncs (cartography_sync workflow)
# ---------------------------------------------------------------------------

# The cartography_sync Temporal workflow runs cartography intel-module syncs
# as a staged pipeline. The workflow itself runs in the main temporal worker;
# its per-module activities run on a separate task queue served by the
# dedicated cartography sync worker image (Dockerfile.cartography, service
# seizu-cartography-worker), which holds only cartography intel credentials.
# Task queue the sync worker polls; the workflow dispatches its module
# activities there.
CARTOGRAPHY_TASK_QUEUE = str_env("CARTOGRAPHY_TASK_QUEUE", "seizu-cartography")
# Which registry modules (cartography_sync/registry.py) scheduled syncs may
# run. Empty or unset → all registered modules; comma-separated names narrow
# the allowlist (e.g. "aws,github,cve"). Set on the web service (config
# validation + UI options) and the scheduled query worker (dispatch).
CARTOGRAPHY_ENABLED_MODULES = parse_enabled_modules(str_env("CARTOGRAPHY_ENABLED_MODULES"))
# Default per-module-run subprocess timeout (seconds); overridable per
# scheduled query via the workflow's timeout_minutes config field.
CARTOGRAPHY_MODULE_TIMEOUT_SECONDS = int_env("CARTOGRAPHY_MODULE_TIMEOUT_SECONDS", 3600)
# How long a module run may wait (seconds) for an overlapping run of the same
# module to finish. Overlap across pipelines, schedules, ticks, and worker
# replicas serializes on the cartography_module child workflow's fixed
# workflow ID (concurrent same-module syncs race on cartography's update tags
# and can delete each other's data).
CARTOGRAPHY_MODULE_WAIT_SECONDS = int_env("CARTOGRAPHY_MODULE_WAIT_SECONDS", 3600)
# Temporal retry attempts for one module-run activity (config errors never
# retry).
CARTOGRAPHY_SYNC_RETRY_ATTEMPTS = int_env("CARTOGRAPHY_SYNC_RETRY_ATTEMPTS", 2)

# ---------------------------------------------------------------------------
# CVE dependency remediation (cve_dependency_remediation workflow)
# ---------------------------------------------------------------------------

# The cve_dependency_remediation Temporal workflow runs a headless coding-agent
# CLI (Claude Code by default) in an ephemeral sandbox: it clones the affected
# repo, upgrades the vulnerable dependency (with any code changes needed for
# compatibility), and opens a PR. The agent does not run the test suite (the
# sandbox usually lacks its dependencies); CI runs the tests on the PR.
# Credentials are phase-isolated: the coding agent never runs with the GitHub token in its
# environment. There is no dedicated enable flag and no per-user permission:
# the workflow runs only when configured (REMEDIATION_GITHUB_TOKEN + an agent
# API key) and is reachable only through the temporal scheduled-query action
# module (SCHEDULED_QUERY_MODULES) via admin-managed scheduled queries —
# disable the scheduled query or remove this configuration to turn it off.

# --- Sandbox coding-agent (shared by any sandbox-agent workflow/tool) --------
# The provider/credential settings for a headless coding-agent CLI run inside a
# sandbox (reporting/services/sandbox_agent.py). Generic on purpose: the
# remediation workflow is one consumer, but the machinery is reusable.

# Which coding-agent CLI to run: "claude" (Claude Code), "codex", or "opencode".
# opencode is multi-provider — set SANDBOX_AGENT_MODEL to a "provider/model" id
# (e.g. "deepseek/deepseek-v4-pro") and the matching provider key is used, falling
# back to the same global *_API_KEY the chat assistant uses (e.g. DEEPSEEK_API_KEY).
SANDBOX_AGENT_PROVIDER = str_env("SANDBOX_AGENT_PROVIDER", "claude")

# E2B template the coding agent's sandboxes are created from -- the agent's and
# the fresh one the change is pushed from: a template built from
# ghcr.io/mappedsky/seizu-e2b-sandbox-image-agent, which carries git, gh and
# every agent CLI, pinned. Pin a build, "<name>:<build id>" (e.g.
# "seizu-agent:4f1c..."); a tag ("seizu-agent:0.1.0") works but can be moved by
# anyone holding the team's API key. Required when the agent runs on E2B cloud.
# Ignored on a self-hosted backend (SANDBOX_DOMAIN set), which does not support
# templates: the run installs gh and the CLI itself there. Ignored on bedrock,
# where the agent runtime's image (SANDBOX_AGENT_BEDROCK_IMAGE) carries the
# tools. The template provides tools only, never credentials.
SANDBOX_AGENT_E2B_TEMPLATE = str_env("SANDBOX_AGENT_E2B_TEMPLATE", "")

# API key for the coding-agent CLI (exported only to the agent phase, e.g. as
# ANTHROPIC_API_KEY). Empty → falls back to the model provider's global
# *_API_KEY (ANTHROPIC_API_KEY for claude/codex; for opencode, the one matching
# the model prefix, e.g. DEEPSEEK_API_KEY). Prefer SANDBOX_AGENT_API_KEY_COMMAND
# for short-lived per-run keys. NOTE for opencode: this key must belong to the
# provider named in SANDBOX_AGENT_MODEL — an Anthropic key with a
# "deepseek/…" model is exported as DEEPSEEK_API_KEY and will fail auth.
SANDBOX_AGENT_API_KEY = str_env("SANDBOX_AGENT_API_KEY", "")

# Optional command run in the worker before each agent run; its stdout
# (stripped) becomes the agent API key for that run. Use this to mint
# short-lived credentials from a broker (e.g. Vault, an LLM-gateway virtual
# key issuer) instead of handing the sandbox the long-lived key attached to
# the Seizu process. Takes precedence over SANDBOX_AGENT_API_KEY.
SANDBOX_AGENT_API_KEY_COMMAND = str_env("SANDBOX_AGENT_API_KEY_COMMAND", "")

# Optional base URL exported to the agent phase as the provider's base-url env
# var (ANTHROPIC_BASE_URL / OPENAI_BASE_URL), so the coding agent talks to an
# LLM gateway/proxy — typically paired with SANDBOX_AGENT_API_KEY_COMMAND
# so the sandbox only ever holds a short-lived gateway key.
SANDBOX_AGENT_BASE_URL = str_env("SANDBOX_AGENT_BASE_URL", "")

# Model for the coding-agent CLI. For claude/codex a bare model override
# (e.g. "claude-sonnet-4-6" for Claude Code's ANTHROPIC_MODEL, codex's --model);
# empty → the CLI's default. For opencode this is required and takes the form
# "provider/model" (e.g. "deepseek/deepseek-v4-pro"), passed as --model. With
# SANDBOX_AGENT_MODEL_PROVIDER=bedrock, see that setting for each CLI's form.
SANDBOX_AGENT_MODEL = str_env("SANDBOX_AGENT_MODEL", "")

# Ephemeral credential-proxy sandbox. When true (and the provider uses a base
# URL — claude/codex, not opencode), a *second, separate* sandbox runs a
# short-lived LiteLLM proxy holding the real provider key, and the agent sandbox
# gets only a budget-capped virtual key pointed at that proxy. The real key never
# enters the untrusted agent VM, and the virtual key dies when the proxy sandbox
# is torn down (its lifetime == the run), so a leak is worthless after the run.
# Off by default. Mutually exclusive with SANDBOX_AGENT_BASE_URL. Requires a
# real key (SANDBOX_AGENT_API_KEY or the global provider key) to seed the
# proxy — the key command is not used in this mode.
SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED = bool_env("SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED", False)
# Max spend (USD) allowed on the per-run virtual key — bounds real-time abuse of
# a key stolen while the proxy is up.
SANDBOX_AGENT_CREDENTIAL_PROXY_MAX_BUDGET = str_env("SANDBOX_AGENT_CREDENTIAL_PROXY_MAX_BUDGET", "5")
# E2B template the proxy sandbox is created from: a template built from
# ghcr.io/mappedsky/seizu-e2b-sandbox-image-proxy (LiteLLM's proxy, hash-locked,
# and nothing else), or any image of your own that runs a `litellm` proxy and
# has curl. Pinned like SANDBOX_AGENT_E2B_TEMPLATE. Used exactly as built:
# nothing is installed or checked at run time. Required when
# SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED is true, which therefore needs E2B
# cloud (a self-hosted backend ignores templates).
SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE = str_env("SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE", "")

# Sandbox provider the coding agent runs on: "e2b" or "bedrock" (Amazon Bedrock
# AgentCore Runtime, on the runtime the SANDBOX_AGENT_BEDROCK_* settings below
# describe -- never the chat sandbox's). Empty → SANDBOX_PROVIDER.
SANDBOX_AGENT_SANDBOX_PROVIDER = str_env("SANDBOX_AGENT_SANDBOX_PROVIDER", "").strip().lower()

# Where the coding agent's model calls go. Empty → the CLI's own provider API
# (Anthropic for claude, OpenAI for codex, the SANDBOX_AGENT_MODEL prefix for
# opencode). "bedrock" → Amazon Bedrock, and SANDBOX_AGENT_MODEL is a Bedrock
# model or inference-profile id: bare for Claude Code, which runs with
# CLAUDE_CODE_USE_BEDROCK (e.g. "us.anthropic.claude-sonnet-4-6");
# "amazon-bedrock/<model id>" for opencode; and for codex, which requires it,
# prefixed with the codex Bedrock provider to use: "amazon-bedrock-runtime/<inference
# profile id>" (bedrock-runtime) or "amazon-bedrock/<model id>" (bedrock-mantle).
# Credentials, in order: a Bedrock API key from SANDBOX_AGENT_API_KEY_COMMAND or
# SANDBOX_AGENT_API_KEY (exported as AWS_BEARER_TOKEN_BEDROCK); with neither,
# the sandbox's own AWS credentials, which only a bedrock sandbox has (its
# runtime's execution role). The global *_API_KEY settings are never used, and
# neither is the credential proxy. Region: SANDBOX_BEDROCK_REGION, else the
# worker's default AWS region.
SANDBOX_AGENT_MODEL_PROVIDER = str_env("SANDBOX_AGENT_MODEL_PROVIDER", "").strip().lower()

# --- The coding agent on Amazon Bedrock AgentCore Runtime ---------------------
# Used when SANDBOX_AGENT_SANDBOX_PROVIDER (or SANDBOX_PROVIDER) is "bedrock".
# A runtime of its own, separate from the chat sandbox's: it needs internet
# access, an image with git, gh and the agent CLI, and -- to call Bedrock
# models with its role -- bedrock:InvokeModel, none of which the chat sandbox
# may have. Its sandboxes keep no files after a run (no storage is mounted).
# Shares SANDBOX_BEDROCK_REGION with the chat sandbox's runtime.

# ECR URI of a linux/arm64 seizu-sandbox/1 image listing the "exec" capability,
# with git, gh and the agent CLI on PATH: an ECR copy of
# ghcr.io/mappedsky/seizu-bedrock-sandbox-image-agent, pinned by digest, or an
# image built from it. Required unless SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME is
# false. Changing it updates the runtime.
SANDBOX_AGENT_BEDROCK_IMAGE = str_env("SANDBOX_AGENT_BEDROCK_IMAGE", "")
# IAM role the runtime runs as. Untrusted repository code can read its
# credentials, so grant only ECR pull, CloudWatch Logs and -- when the agent
# calls Bedrock with the role -- bedrock:InvokeModel* on the models it uses.
# Required unless SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME is false.
SANDBOX_AGENT_BEDROCK_ROLE_ARN = str_env("SANDBOX_AGENT_BEDROCK_ROLE_ARN", "")
# Comma-separated subnet and security-group ids. Both set → VPC mode, which
# needs a route to the internet (a NAT gateway): the agent clones, installs and
# calls its model API. Both empty → PUBLIC mode.
SANDBOX_AGENT_BEDROCK_SUBNETS = [v.strip() for v in list_env("SANDBOX_AGENT_BEDROCK_SUBNETS", []) if v.strip()]
SANDBOX_AGENT_BEDROCK_SECURITY_GROUPS = [
    v.strip() for v in list_env("SANDBOX_AGENT_BEDROCK_SECURITY_GROUPS", []) if v.strip()
]
# Runtime name. Empty derives "seizu_agent_<deployment id>".
SANDBOX_AGENT_BEDROCK_RUNTIME_NAME = str_env("SANDBOX_AGENT_BEDROCK_RUNTIME_NAME", "")
# ARN of a runtime an operator manages (SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME=false),
# read directly instead of found by name.
SANDBOX_AGENT_BEDROCK_RUNTIME_ARN = str_env("SANDBOX_AGENT_BEDROCK_RUNTIME_ARN", "").strip()
# Runtime endpoint invoked; DEFAULT follows the latest version.
SANDBOX_AGENT_BEDROCK_QUALIFIER = str_env("SANDBOX_AGENT_BEDROCK_QUALIFIER", "DEFAULT")
# Whether Seizu creates and updates the runtime (from the Temporal worker).
# false: an operator manages it, and Seizu only checks that the version the
# endpoint serves speaks HTTP and mounts no workspace. The session lifetime is
# REMEDIATION_TIMEOUT_SECONDS plus a margin, capped at 8 hours.
SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME = bool_env("SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME", True)

# Hard timeout for one remediation run (all sandbox phases). A full clone →
# upgrade → test → PR cycle on a large repo can take tens of minutes.
REMEDIATION_TIMEOUT_SECONDS = int_env("REMEDIATION_TIMEOUT_SECONDS", 1800)

# --- Post-push CI watch --------------------------------------------------
# After pushing a PR the workflow watches its check suite so a bump that
# breaks CI is not silently left failing: relevant failures get a coding-agent
# fix run (pushed to the same branch), irrelevant ones get an explanatory PR
# comment. All watching is durable Temporal timers plus a short read-only
# GitHub API activity in the worker — no sandbox is opened until a fix run is
# actually needed.

# Total time to wait for one PR's checks to settle (including re-runs after a
# fix push). 0 disables the CI watch entirely.
REMEDIATION_CI_MAX_WAIT_SECONDS = int_env("REMEDIATION_CI_MAX_WAIT_SECONDS", 3600)

# How often to poll the PR's check status while waiting.
REMEDIATION_CI_POLL_SECONDS = int_env("REMEDIATION_CI_POLL_SECONDS", 120)

# A check still queued (never started) after this long is ignored by the watch
# — CI that never schedules a runner (offline self-hosted runner, disabled
# app) would otherwise stall every poll until the max wait.
REMEDIATION_CI_QUEUED_STUCK_SECONDS = int_env("REMEDIATION_CI_QUEUED_STUCK_SECONDS", 1800)

# Max coding-agent CI-fix runs per PR (each is a full sandbox agent session —
# this bounds spend). A run counts when its agent starts; one that fails before
# then counts nothing. 0 → watch and record the CI outcome but never fix.
REMEDIATION_CI_FIX_MAX_ATTEMPTS = int_env("REMEDIATION_CI_FIX_MAX_ATTEMPTS", 1)

# Optional expected SHA-256 of the pinned gh release tarball for the sandbox's
# architecture (linux_amd64 on E2B, linux_arm64 on Bedrock). When
# set, the install verifies gh against this out-of-band digest (an independent
# pin) instead of the release's own checksums file. Since the installed gh later
# handles the GitHub token, set this for a supply-chain guarantee wherever gh is
# installed at run time. Empty → verify against the release checksums only.
REMEDIATION_GH_SHA256 = str_env("REMEDIATION_GH_SHA256", "")

# GitHub CLI (gh) version the sandbox installs when it isn't already present,
# which with the agent template or image is only on a self-hosted E2B backend
# (SANDBOX_DOMAIN). Pinned rather than "latest" to avoid
# version drift; bump deliberately. Pair with REMEDIATION_GH_SHA256 for an
# independent supply-chain pin of that version's tarball.
REMEDIATION_GH_VERSION = str_env("REMEDIATION_GH_VERSION", "2.62.0")

# GitHub host the target repositories live on. "github.com" or a GitHub
# Enterprise Server hostname (e.g. "github.example.com").
REMEDIATION_GITHUB_HOST = str_env("REMEDIATION_GITHUB_HOST", "github.com")

# GitHub token used to clone the repo (setup phase), push/open the PR (push
# phase) — never present while the coding agent runs — and by the worker-side
# CI watch (read checks, post triage comments). Direct mode: a fine-grained
# PAT scoped to the target repos (contents + pull requests write; issues
# write and checks/commit-statuses read for the CI watch). Fork mode
# (REMEDIATION_USE_FORK): a fine-grained PAT cannot span the bot's forks and
# another owner's targets (and fork creation needs Administration:write) —
# use a classic PAT on a machine account (public_repo, or repo for private
# targets). Full walkthrough: docs/root/install/temporal-workflows.md,
# "GitHub token setup". Keep branch protection on: PR review is the gate.
REMEDIATION_GITHUB_TOKEN = str_env("REMEDIATION_GITHUB_TOKEN", "")

# Fork-based flow: when true, the push phase pushes the work branch to a
# bot-owned fork of the target repository (created on demand via the GitHub
# API) and opens a cross-repo PR (fork-owner:branch → target base branch)
# instead of writing a branch into the target repo. Use when the token cannot
# — or should not — push to the target repositories. CI-fix runs clone and
# push the PR branch on the fork; credential phase isolation is unchanged.
REMEDIATION_USE_FORK = bool_env("REMEDIATION_USE_FORK", False)

# Organization that owns the bot forks when REMEDIATION_USE_FORK is on; empty
# → forks are created under the token user's account.
REMEDIATION_FORK_ORG = str_env("REMEDIATION_FORK_ORG", "")

# git author identity for the remediation commits.
REMEDIATION_GIT_USER = str_env("REMEDIATION_GIT_USER", "seizu-remediation-bot")
REMEDIATION_GIT_EMAIL = str_env("REMEDIATION_GIT_EMAIL", "seizu-remediation@localhost")

# --- Remediation reconciliation ------------------------------------------
# A Temporal Schedule revisits every open remediation PR Seizu tracks: it
# records merges, closes and CI state, resumes CI-fix runs within the PR's
# REMEDIATION_CI_FIX_MAX_ATTEMPTS budget, rebases PRs whose base branch has
# moved (below), and closes PRs whose vulnerability is gone. It runs when
# REMEDIATION_GITHUB_TOKEN is set.

# Rebase a PR onto its moved base branch when GitHub reports it must be up to
# date to merge (mergeable_state "behind", which only a base branch requiring
# up-to-date branches produces). GitHub performs the rebase; nothing runs in a
# sandbox. At most once per base-branch commit. False leaves such PRs behind.
REMEDIATION_REBASE_WHEN_BEHIND = bool_env("REMEDIATION_REBASE_WHEN_BEHIND", True)

# Max coding-agent sessions per PR spent resolving merge conflicts with its
# base branch (mergeable_state "dirty", or a rebase GitHub refused). A conflict
# is retried only after the base branch moves again. A fix counts when its agent
# starts: one that fails before then counts nothing and is tried again, and a
# change that re-applies cleanly is pushed without the agent and counts
# nothing. 0 → never resolve conflicts.
REMEDIATION_CONFLICT_FIX_MAX_ATTEMPTS = int_env("REMEDIATION_CONFLICT_FIX_MAX_ATTEMPTS", 2)

# Seconds between full visits of each open tracked PR (merges, closes, CI,
# whether it is still needed). 0 removes the schedule, base polling included.
REMEDIATION_RECONCILE_INTERVAL_SECONDS = int_env("REMEDIATION_RECONCILE_INTERVAL_SECONDS", 3600)

# Seconds between base-branch polls. Each poll reads the head commit of every
# base branch an open tracked PR targets -- one conditional request per branch,
# free when the branch has not moved -- and visits at once the PRs whose base
# moved, so a conflict or a required rebase is handled within about this long
# of the push that caused it. Also when a PR's full visit falls due. 0, or a
# value not below REMEDIATION_RECONCILE_INTERVAL_SECONDS, turns polling off.
REMEDIATION_BASE_POLL_INTERVAL_SECONDS = int_env("REMEDIATION_BASE_POLL_INTERVAL_SECONDS", 300)

# Timeout in seconds for overall FastAPI request handling and the Gunicorn
# worker watchdog. Ordinary requests that exceed this limit receive a 504.
API_REQUEST_TIMEOUT = int_env("API_REQUEST_TIMEOUT", 60)

# Timeout in seconds for JWKS endpoint HTTP requests used to fetch signing keys.
JWKS_FETCH_TIMEOUT = int_env("JWKS_FETCH_TIMEOUT", 10)

# Connection and read timeouts (in seconds) for AWS boto3 clients such as SQS.
AWS_CONNECT_TIMEOUT = int_env("AWS_CONNECT_TIMEOUT", 5)
AWS_READ_TIMEOUT = int_env("AWS_READ_TIMEOUT", 30)

# Timeout in seconds for SQL statement execution (asyncpg/PostgreSQL only).
SQL_STATEMENT_TIMEOUT = int_env("SQL_STATEMENT_TIMEOUT", 30)

# Timeout in seconds for Slack API calls.
SLACK_TIMEOUT = int_env("SLACK_TIMEOUT", 30)

# Whether to enable HSTS (HTTP Strict Transport Security) headers.
# Set to True in production to enforce HTTPS. Disable in development or when
# running behind an SSL-terminating load balancer.
TALISMAN_FORCE_HTTPS = bool_env("TALISMAN_FORCE_HTTPS", True)

# PostgreSQL database URL for Seizu-managed application records. Keep
# credentials out of this value and provide them through SQL_DATABASE_USER and
# SQL_DATABASE_PASSWORD so secret managers can manage only the password.
# Credential-bearing URLs remain supported for backward compatibility.
# Example: postgresql://postgres:5432/seizu
SQL_DATABASE_URL = str_env("SQL_DATABASE_URL", "")
# Optional credentials overlaid on SQL_DATABASE_URL.
SQL_DATABASE_USER = str_env("SQL_DATABASE_USER", "")
SQL_DATABASE_PASSWORD = str_env("SQL_DATABASE_PASSWORD", "")

_LEGACY_PERSISTENCE_SETTINGS = frozenset(
    {
        "REPORT_STORE_BACKEND",
        "DYNAMODB_TABLE_NAME",
        "DYNAMODB_REGION",
        "DYNAMODB_ENDPOINT_URL",
        "DYNAMODB_CREATE_TABLE",
        "CHAT_CHECKPOINT_BACKEND",
        "CHAT_CHECKPOINT_TABLE_NAME",
        "CHAT_CHECKPOINT_ENABLE_COMPRESSION",
        "CHAT_CHECKPOINT_S3_BUCKET",
        "CHAT_CHECKPOINT_S3_ENDPOINT_URL",
        "CHAT_CHECKPOINT_S3_KEY_PREFIX",
        "CHAT_CHECKPOINT_TTL_SECONDS",
    }
)


def validate_persistence_settings() -> None:
    """Reject removed persistence selectors before any database is touched."""
    configured = sorted(name for name in _LEGACY_PERSISTENCE_SETTINGS if name in os.environ)
    if not configured:
        return
    names = ", ".join(configured)
    raise RuntimeError(
        "Legacy DynamoDB persistence configuration is no longer supported: "
        f"{names}. Migrate durable data before upgrading, remove these settings, "
        "and configure SQL_DATABASE_* plus CHAT_CHECKPOINT_DATABASE_* instead. "
        "See docs/root/install/upgrading.md#migrating-from-dynamodb-to-postgresql."
    )


# Master switch for the chat assistant. When false the chat routes are not
# registered, checkpoint storage is not initialized, and the frontend hides the
# Chat UI (surfaced via GET /api/v1/config -> features.chat).
CHAT_ENABLED = bool_env("CHAT_ENABLED", False)

# LLM provider sentinel for the chat assistant. "mock" keeps local/dev chat
# deterministic and keyless; any other value routes through LiteLLM, so the
# supported provider/model surface is whatever LiteLLM supports rather than a
# fixed allowlist. Legacy values ("openai", "anthropic", "gemini", "deepseek")
# still work and namespace a bare CHAT_LLM_MODEL; new deployments can leave this
# at "litellm" and set a fully-qualified CHAT_LLM_MODEL instead.
CHAT_LLM_PROVIDER = str_env("CHAT_LLM_PROVIDER", "mock")
# LiteLLM model identifier for the chat assistant. Required whenever
# CHAT_LLM_PROVIDER is not "mock"; Seizu fails fast at startup if a real provider
# is selected without one. Prefer a provider-namespaced string
# (e.g. "openai/gpt-4o", "anthropic/claude-3-5-sonnet-latest",
# "gemini/gemini-2.0-flash", "deepseek/deepseek-reasoner"). A bare model name is
# namespaced using the legacy CHAT_LLM_PROVIDER value.
CHAT_LLM_MODEL = str_env("CHAT_LLM_MODEL", "")
# Optional API key override passed to LiteLLM. If empty, the legacy
# provider-specific env vars below are used, then LiteLLM's own per-provider
# environment lookup applies (OPENAI_API_KEY, ANTHROPIC_API_KEY, etc.).
CHAT_LLM_API_KEY = str_env("CHAT_LLM_API_KEY", "")
# Optional OpenAI-compatible base URL (LiteLLM api_base). Set this to point chat
# at a self-hosted LiteLLM proxy or other gateway/private endpoint; it now
# applies regardless of which model/provider is selected.
CHAT_LLM_BASE_URL = str_env("CHAT_LLM_BASE_URL", "")
# Generation controls for real chat providers.
CHAT_LLM_TEMPERATURE = float_env("CHAT_LLM_TEMPERATURE", 0.2)
# Per-call output token cap. Kept generous so most answers finish in one shot;
# replies still truncated by it are auto-continued server-side (see below).
# Explicit per-call output cap. 0 (the default) derives it from the model
# instead -- see CHAT_LLM_MAX_OUTPUT_TOKENS_CAP. A non-zero value still gets
# clamped to what the provider accepts, since asking above a model's ceiling is
# refused outright rather than quietly reduced.
#
# This defaulted to 4096, which silently broke the planner on every reasoning
# model: reasoning and answer share one allowance, so a structured call spent
# the whole 4096 thinking and returned zero content, and planner_node fell back
# to a one-step plan -- disabling the orchestrator's parallelism entirely,
# because parallelism operates on independent plan steps (AGT-019).
CHAT_LLM_MAX_TOKENS = int_env("CHAT_LLM_MAX_TOKENS", 0)
# Ceiling applied to the model's own max_output_tokens when CHAT_LLM_MAX_TOKENS
# is 0. Not a flat output size: models we run report ceilings from 16,384
# (gpt-4o) to 393,216 (deepseek-v4-pro), so the effective value is
# min(this, the model's ceiling) and no per-model configuration is needed.
CHAT_LLM_MAX_OUTPUT_TOKENS_CAP = int_env("CHAT_LLM_MAX_OUTPUT_TOKENS_CAP", 32_768)
# How much of the output allowance a reasoning model may spend thinking:
# LiteLLM's fixed vocabulary: "default", "none", "minimal", "low", "medium",
# "high", or "xhigh". Empty also uses the provider's default.
# LiteLLM translates this into each provider's native shape (Anthropic/DeepSeek
# `thinking`, Gemini `thinkingConfig`, OpenAI `reasoning_effort`), so this stays
# the one portable knob; sending a provider-native parameter instead would
# re-introduce the special-casing LiteLLM was adopted to remove.
CHAT_LLM_REASONING_EFFORT = str_env("CHAT_LLM_REASONING_EFFORT", "")
# Per-stage overrides, empty to inherit CHAT_LLM_REASONING_EFFORT. The stages
# want opposite things: reasoning is what decomposition and judgment are for,
# while a classifier and a report-writer only lose answer allowance to it.
# Measured on deepseek-v4-pro: at a 32,768 cap, "low" produced the same plan
# shape as the provider default 31% faster.
# The router is the one stage with a measured default. Its entire output is a
# single label, so its reasoning cannot change anything downstream except that
# label -- unlike the planner, whose output *is* the structure of everything
# after it. Measured on deepseek-v4-pro across 21 cases: routing stayed 21/21
# correct with reasoning off while median output halved (78 -> 37 tokens), on
# every turn. Set to "" to restore the provider's default.
CHAT_LLM_ROUTER_REASONING_EFFORT = str_env("CHAT_LLM_ROUTER_REASONING_EFFORT", "none")
# Graded down rather than left to the provider. Unset is the model's own default,
# which on a reasoning model is a great deal of thinking for a structured plan:
# measured at 6,621 output tokens for a plan whose JSON is under a thousand, and
# 110s of a 1,194s turn. Note that a provider's levels may not be the four
# written here -- DeepSeek collapses medium/high/xhigh into one and defaults to
# it, so only "low" and "max" differ from leaving this unset (AGT-033).
CHAT_LLM_PLANNER_REASONING_EFFORT = str_env("CHAT_LLM_PLANNER_REASONING_EFFORT", "low")
CHAT_LLM_WORKER_REASONING_EFFORT = str_env("CHAT_LLM_WORKER_REASONING_EFFORT", "")
# The worker's summary passes, which run on the worker's model but are doing a
# different job: writing down what the step already established rather than
# deciding what to do next. Empty inherits CHAT_LLM_WORKER_REASONING_EFFORT.
CHAT_LLM_WORKER_SUMMARY_REASONING_EFFORT = str_env("CHAT_LLM_WORKER_SUMMARY_REASONING_EFFORT", "")
CHAT_LLM_VERIFIER_REASONING_EFFORT = str_env("CHAT_LLM_VERIFIER_REASONING_EFFORT", "")
# The sandbox sub-agent's own loop. It is the highest-volume stage there is, so
# what it spends thinking on each of its many iterations dominates a delegating
# turn. Empty inherits CHAT_LLM_WORKER_REASONING_EFFORT.
CHAT_LLM_SANDBOX_REASONING_EFFORT = str_env("CHAT_LLM_SANDBOX_REASONING_EFFORT", "")
# Same reasoning as the planner's. Measured at 10,084 output tokens for an answer
# of about 2,400 -- roughly three quarters of it thinking -- and 229s of a
# 1,194s turn (AGT-033).
CHAT_LLM_SYNTHESIZER_REASONING_EFFORT = str_env("CHAT_LLM_SYNTHESIZER_REASONING_EFFORT", "low")
CHAT_LLM_TIMEOUT_SECONDS = int_env("CHAT_LLM_TIMEOUT_SECONDS", 60)
CHAT_LLM_MAX_RETRIES = int_env("CHAT_LLM_MAX_RETRIES", 2)
# When a final answer is cut off by the output-token limit (finish_reason
# "length"), Seizu transparently asks the model to continue and stitches the
# pieces into one seamless response. These bound that loop. Set MAX_CONTINUATIONS
# to 0 to disable auto-continuation (falling back to the manual "Continue
# response" button). MAX_RESPONSE_CHARS is a hard ceiling on the stitched length
# (0 disables it); the loop also stops as soon as a continuation adds no new text.
CHAT_LLM_MAX_CONTINUATIONS = int_env("CHAT_LLM_MAX_CONTINUATIONS", 2)
CHAT_LLM_MAX_RESPONSE_CHARS = int_env("CHAT_LLM_MAX_RESPONSE_CHARS", 60_000)
# Maximum prior messages/tokens sent to the LLM. Checkpoints may retain more
# messages for UI history; this separate cap controls model cost, latency, and
# provider context pressure.
CHAT_LLM_CONTEXT_MAX_MESSAGES = int_env("CHAT_LLM_CONTEXT_MAX_MESSAGES", 80)
# Tokens, counted with the provider's own tokenizer. This replaced a
# 120,000-*character* cap: measured against real tool payloads the conversion is
# 3.0 chars/token rather than the 4 the code assumed, so the old cap admitted
# about a third more tokens than intended, and worst exactly when payloads were
# largest (structured data tokenizes worse than prose). 40,000 is that cap's
# measured token equivalent. 0 means "whatever the model's window allows".
CHAT_LLM_CONTEXT_MAX_TOKENS = int_env("CHAT_LLM_CONTEXT_MAX_TOKENS", 40_000)
# Share of the model's input window that history may occupy. The remainder is
# for the system prompt, tool schemas, the session digest, this turn's tool
# results and the reply. The effective history budget is the smaller of this and
# CHAT_LLM_CONTEXT_MAX_TOKENS -- a ceiling, not a target, so pointing Seizu at a
# million-token model does not silently multiply the cost of every call.
CHAT_LLM_CONTEXT_WINDOW_SHARE = float_env("CHAT_LLM_CONTEXT_WINDOW_SHARE", 0.5)
# Override the model's input window instead of taking it from litellm's model
# database. 0 derives it, which is almost always right.
CHAT_LLM_CONTEXT_WINDOW_TOKENS = int_env("CHAT_LLM_CONTEXT_WINDOW_TOKENS", 0)
# Window assumed for a model litellm does not know -- typically self-hosted or
# custom. Small on purpose: guessing low wastes part of a window, guessing high
# fails the turn. Raise it (or set CHAT_LLM_CONTEXT_WINDOW_TOKENS) when running
# a large-context model litellm cannot identify.
CHAT_LLM_CONTEXT_WINDOW_FALLBACK_TOKENS = int_env("CHAT_LLM_CONTEXT_WINDOW_FALLBACK_TOKENS", 32_768)
# Fraction of the window held back when sizing a call. Our count is an
# under-estimate by construction -- providers frame each message with tokens we
# never see, and a tokenizer resolved by name can differ from the one the
# endpoint runs -- and under-counting is the direction that fails the call.
CHAT_LLM_CONTEXT_SAFETY_MARGIN = float_env("CHAT_LLM_CONTEXT_SAFETY_MARGIN", 0.05)
# Emit explicit prompt-cache breakpoints for providers that need them (Anthropic
# caches nothing without them; measured at 0 cached tokens over a five-call turn,
# against 6,513 read back on the next call once a breakpoint was placed).
# Providers with automatic prefix caching are unaffected either way.
CHAT_LLM_PROMPT_CACHE_ENABLED = bool_env("CHAT_LLM_PROMPT_CACHE_ENABLED", True)
# Anthropic will not cache a prefix shorter than this, so a smaller system
# prompt is left unmarked rather than reshaped into blocks for nothing.
CHAT_LLM_PROMPT_CACHE_MIN_TOKENS = int_env("CHAT_LLM_PROMPT_CACHE_MIN_TOKENS", 1_024)
# Disclose the tools declared by the skills a plan step names, from the start of
# the step, instead of only once the skill renders. The declaration is the skill
# author naming exactly what the workflow uses, so there is nothing to learn by
# waiting -- and waiting churns the tool list mid-turn, which is the head of the
# provider's cached prefix and invalidates everything behind it. Scoped to the
# skills the step names: unioning every enabled skill's declaration describes
# the catalogue rather than the need, and took a measured turn from 1 bound tool
# to 43.
# The cost is a larger tool list up front, cached after the first call.
# Set false to disclose only on render.
CHAT_LLM_DISCLOSE_SKILL_TOOLS = bool_env("CHAT_LLM_DISCLOSE_SKILL_TOOLS", True)
# Log which part of a request (model, system prompt, tools, messages) changed
# since the previous call of the same kind, which is what a prompt-cache miss
# never tells you on its own. Off by default: it is a debugging aid, and it
# token-counts every component of every call. Anthropic ships an equivalent as a
# beta, but its beta header is one our LiteLLM version builds from feature
# detection and will not take from a caller, so the request is rejected outright
# -- and this works on providers with automatic prefix caching too, where no
# such feature exists.
CHAT_LLM_CACHE_DIAGNOSTICS = bool_env("CHAT_LLM_CACHE_DIAGNOSTICS", False)
# Condense the oldest turns of a long conversation instead of dropping them.
# Truncation lost what the conversation had said, and moved the boundary on
# every turn -- the worst shape for a prompt cache, since the prefix changed each
# time. Compaction cuts back past the budget in chunks so the condensed block
# stays byte-identical for the many turns it takes to refill.
CHAT_LLM_HISTORY_COMPACTION = bool_env("CHAT_LLM_HISTORY_COMPACTION", True)
# How far back a compaction cuts, as a fraction of the history budget. Lower
# compacts less often but keeps less history; at 1.0 it would compact on nearly
# every turn, which is the behaviour this replaced.
CHAT_LLM_HISTORY_COMPACTION_TARGET = float_env("CHAT_LLM_HISTORY_COMPACTION_TARGET", 0.5)
# Ceiling on the condensed block itself. It grows with the conversation, and
# something has to stop it; past this the oldest lines are shed, which is the one
# deeper prefix rewrite this design accepts.
CHAT_LLM_HISTORY_SUMMARY_MAX_TOKENS = int_env("CHAT_LLM_HISTORY_SUMMARY_MAX_TOKENS", 1_500)
# ...but only while that list stays small enough to be worth it: skills are
# user-authored, and disclosing a large declaration up front is just binding
# every tool on every call. Above this many tokens of tool schema, fall back to
# disclosing on render. Scale and rationale: CTX-006 in
# docs/root/dev/decisions/chat-context.md.
CHAT_LLM_DISCLOSE_SKILL_TOOLS_MAX_TOKENS = int_env("CHAT_LLM_DISCLOSE_SKILL_TOOLS_MAX_TOKENS", 6_000)
# Optional full prompt override. Leave empty to use Seizu's provider-aware
# security-dashboard prompt.
CHAT_LLM_SYSTEM_PROMPT = str_env("CHAT_LLM_SYSTEM_PROMPT", "")
# When true, the model sees available skills first and lets rendered skills
# disclose which tools to use. When false, the model sees both chat-safe tools
# and skills up front, matching the normal MCP list-tools/list-prompts shape.
# Also decides how a sandbox sub-agent reaches tools outside its bound set
# (SBX-004). Not an authorization boundary -- AGT-002.
CHAT_LLM_PROGRESSIVE_DISCLOSURE = bool_env("CHAT_LLM_PROGRESSIVE_DISCLOSURE", True)
# Maximum model-requested structured skill/tool calls the chat agent will execute
# during one assistant turn. This bounds progressive skill rendering plus
# follow-on tool calls so a model cannot loop indefinitely.
CHAT_LLM_MAX_AUTO_ACTIONS = int_env("CHAT_LLM_MAX_AUTO_ACTIONS", 12)
# Maximum model-requested tool calls to run concurrently during one auto-action
# batch. Tool handlers are async, so this uses asyncio concurrency rather than
# a threadpool for the normal Neo4j/store I/O path.
CHAT_LLM_MAX_PARALLEL_TOOL_CALLS = int_env("CHAT_LLM_MAX_PARALLEL_TOOL_CALLS", 4)

# Plan -> dispatch -> verify orchestration for complex chat requests. When off,
# every turn takes the existing single-agent (gather -> act) path; the router
# node short-circuits to "simple" with no extra LLM call, so behavior is
# unchanged. When on, a cheap router classifies each turn and routes multi-step
# requests through a planner, a dispatcher that runs scoped sub-agent workers
# (parallel when steps are independent), and a verify gate with bounded retry.
CHAT_ORCHESTRATOR_ENABLED = bool_env("CHAT_ORCHESTRATOR_ENABLED", True)
# Maximum number of steps the planner may emit for one orchestrated turn.
CHAT_ORCHESTRATOR_MAX_STEPS = int_env("CHAT_ORCHESTRATOR_MAX_STEPS", 8)
# Planner generation budget. Thinking models need more room than the compact
# router/verifier schemas so their final JSON is not crowded out by reasoning.
# Planner output ceiling. 0 (the default) means "whatever the model allows",
# derived the same way every other output ceiling now is. This was 4096, which
# is *below* what a reasoning model needs to think and then emit a plan, so the
# planner returned nothing and fell back to a one-step plan on every turn --
# and a one-step plan removes the orchestrator's parallelism entirely (AGT-019).
CHAT_ORCHESTRATOR_PLANNER_MAX_TOKENS = int_env("CHAT_ORCHESTRATOR_PLANNER_MAX_TOKENS", 0)
# Characters of prior-step output a worker may be given, split across the step's
# dependencies. A dependency is the reason a step can do its job: at 2,000 each,
# a 19-finding CVE list reached the reachability step truncated, and the result
# was failed for the incomplete coverage that caused.
CHAT_ORCHESTRATOR_DEPENDENCY_CONTEXT_MAX_CHARS = int_env("CHAT_ORCHESTRATOR_DEPENDENCY_CONTEXT_MAX_CHARS", 16_000)
# Maximum verify-driven retry cycles before the orchestrator synthesizes an
# answer from whatever steps passed. Bounds self-correction so a persistently
# failing step cannot loop forever.
CHAT_ORCHESTRATOR_MAX_ITERATIONS = int_env("CHAT_ORCHESTRATOR_MAX_ITERATIONS", 3)
# Maximum steps one mapped step may expand into, once the step it maps over has
# run and its items are known (AGT-023). Bounds a collection nobody wrote down:
# a step mapping over "every CVE in the graph" is cut to this many, and the run
# reports the coverage it did not have. 0 disables expansion, and a mapped step
# then runs once, iterating internally.
CHAT_ORCHESTRATOR_MAX_EXPANSION = int_env("CHAT_ORCHESTRATOR_MAX_EXPANSION", 8)
# Maximum independent steps the dispatcher runs concurrently in one batch.
# This bounds one turn. Cluster-wide concurrency is bounded by the Temporal
# worker's activity slots (TEMPORAL_MAX_CONCURRENT_ACTIVITIES) once steps are
# distributed, so raising this for a wide investigation does not by itself let
# one turn take the whole fleet.
# Matched to CHAT_ORCHESTRATOR_MAX_EXPANSION: a step that expands into more
# children than this is split across batches that run one after another, so a
# stage costs a multiple of its slowest step for no reason but the setting
# (AGT-020).
CHAT_ORCHESTRATOR_MAX_PARALLEL = int_env("CHAT_ORCHESTRATOR_MAX_PARALLEL", 8)
# Run each independent plan step of a batch as its own Temporal activity instead
# of a coroutine inside the turn's activity (AGT-018). Steps are then placed
# across the worker fleet, time out and fail independently, and are visible in
# the Temporal UI. Interactive turns only: a headless run has no admitted turn
# and no event log for a distributed step to report progress into.
CHAT_ORCHESTRATOR_DISTRIBUTED_ENABLED = bool_env("CHAT_ORCHESTRATOR_DISTRIBUTED_ENABLED", True)
# Batches smaller than this stay in-process. A single step gains nothing from
# being scheduled elsewhere and pays a serialization boundary for it.
CHAT_ORCHESTRATOR_DISTRIBUTED_MIN_STEPS = int_env("CHAT_ORCHESTRATOR_DISTRIBUTED_MIN_STEPS", 2)
# How long one distributed step may run before Temporal stops it. Bounded well
# under CHAT_TURN_TIMEOUT_SECONDS so the turn keeps time to verify and answer
# with whatever the other steps produced.
CHAT_ORCHESTRATOR_DISTRIBUTED_STEP_TIMEOUT_SECONDS = int_env("CHAT_ORCHESTRATOR_DISTRIBUTED_STEP_TIMEOUT_SECONDS", 600)
# Serialized step results larger than this are written to the report store and
# passed by reference, rather than through Temporal history. A step's full call
# trace is bounded per call by CHAT_TOOL_RESULT_MAX_BYTES, so a step that made
# dozens of calls can exceed what Temporal will carry.
CHAT_ORCHESTRATOR_DISTRIBUTED_INLINE_MAX_BYTES = int_env("CHAT_ORCHESTRATOR_DISTRIBUTED_INLINE_MAX_BYTES", 262_144)
# Compatibility guard for runs with all shared budget dimensions disabled.
# Normal interactive and headless plans use the shared run-level
# token/cost/call ledger instead of stopping at a per-step action count.
# A budgeted run is bounded by CHAT_ORCHESTRATOR_STEP_BUDGET_OVERRUN instead,
# which is proportional to the work the planner expected rather than a flat
# count, so a large headless plan is not truncated at an arbitrary action.
CHAT_ORCHESTRATOR_WORKER_MAX_ACTIONS = int_env("CHAT_ORCHESTRATOR_WORKER_MAX_ACTIONS", 24)
# Multiple of the planner's per-step token estimate at which a step is stopped
# and asked to summarize what it has. The estimate itself only downgrades the
# step to the economy model; stopping there would kill work the planner merely
# under-estimated. Without a ceiling one step can consume the whole run budget
# and starve every step after it.
# Raised from 3.0 once the ceiling began counting delegated sandbox spend. The
# planner's per-step estimates (4k/8k/16k by complexity) were set when a step's
# total meant its own loop only, so against a total that now includes a sandbox
# sub-agent they are an order of magnitude low: a medium step was cut at 24,000
# four times in a row, burning 121,643 tokens to fail four times where one
# uninterrupted attempt had answered completely. 12x puts a medium step near the
# ~80k per step the successful configuration actually used.
CHAT_ORCHESTRATOR_STEP_BUDGET_OVERRUN = float_env("CHAT_ORCHESTRATOR_STEP_BUDGET_OVERRUN", 12.0)
# How far past its fair share of the remaining run budget a step may go before
# it is stopped. 1.0 makes the share a hard cut; a large value lets one step use
# everything outside the finalization reserve. Below it the step is only
# degraded and asked to converge, so this is the point at which a step is ended
# rather than pressured.
#
# 1.0 because a three-arm, three-sample sweep (1.0 / 2.0 / effectively
# unbounded) found no discernible difference: every usable sample consumed the
# whole spendable budget, ended in finalization, and failed a verification, with
# within-arm spread (449-1,114 characters) as large as anything between arms.
# Chosen for the strongest sibling protection at no measured cost, not because
# it scored best. The ceiling is not the binding constraint -- the run budget
# is, and the work does not fit inside it.
# How far past its fair share of the run budget a step may go before it is
# stopped outright. The share exists so no step starves its siblings, which is a
# scheduling concern; at 1.0 it was also the execution cut, and so became the
# thing that ended every long investigation measured here -- four consecutive
# runs stopped on it while the run budget sat at ~80% unspent and the cost
# budget at ~16%. Above 1.0 the share still fires as a *signal* (the step
# degrades and is told to converge); what changes is that a step with no sibling
# contending can use what the run can actually spend. Useless work is now caught
# by loop detection rather than by rationing (AGT-017).
CHAT_ORCHESTRATOR_STEP_SHARE_HARD_MULTIPLE = float_env("CHAT_ORCHESTRATOR_STEP_SHARE_HARD_MULTIPLE", 3.0)
# Consecutive tool calls with nothing new in them before a step is stopped as
# stuck. A full window is required, so occasional legitimate repetition (polling,
# re-reading a file just written) does not trip it.
CHAT_ORCHESTRATOR_STUCK_CALL_WINDOW = int_env("CHAT_ORCHESTRATOR_STUCK_CALL_WINDOW", 8)
# Episodic recall between sub-agents within one step. Each sandbox__delegate
# call runs a fresh subagent that knows nothing of the previous one, so without
# this they re-derive the same ground -- one observed step made 136 delegations
# and 678 graph queries answering a question about eight CVEs. Entries are the
# prior sub-agents' own task/outcome pairs, replayed into the next one's prompt.
# Set the recall budget to 0 to disable.
CHAT_EPISODIC_RECALL_MAX_CHARS = int_env("CHAT_EPISODIC_RECALL_MAX_CHARS", 4_000)
# Entries retained before the oldest are shed. Bounds memory and keeps recall
# relevant: recent sub-agents cover ground the next one is likeliest to repeat.
CHAT_EPISODIC_MAX_ENTRIES = int_env("CHAT_EPISODIC_MAX_ENTRIES", 20)
# The same carry one scope out: what earlier *turns* of the conversation already
# established, held in the thread's checkpoint. Without it a follow-up turn
# re-ran the previous turn's queries on top of its own work, because nothing
# said they had been run. Entries are sub-agent task/outcome pairs; receipts are
# the files earlier turns left in the (now persistent) sandbox, which is the
# difference between reading data and fetching it again.
CHAT_SESSION_MEMORY_MAX_ENTRIES = int_env("CHAT_SESSION_MEMORY_MAX_ENTRIES", 30)
CHAT_SESSION_MEMORY_MAX_RECEIPTS = int_env("CHAT_SESSION_MEMORY_MAX_RECEIPTS", 40)
# Budget for the same material in the *top-level* agent's prompt (planner,
# worker, single-agent loop) rather than a sub-agent's. Smaller, because that
# model needs to know the data exists in order not to plan a re-fetch, not to
# work with it. Set 0 to disable the digest without disabling the carry.
CHAT_SESSION_MEMORY_DIGEST_MAX_CHARS = int_env("CHAT_SESSION_MEMORY_DIGEST_MAX_CHARS", 2_000)
# Corrective retries when a worker ends a turn without calling the sentinel that
# submits its step result. A step ends on that explicit call, never on the model
# simply going quiet, so a plain-text turn is a protocol violation the worker
# points out and re-asks. After this many retries it falls back to reading the
# text as the result, so a model that will not use the protocol still finishes.
CHAT_ORCHESTRATOR_WORKER_FINALIZE_RETRIES = int_env("CHAT_ORCHESTRATOR_WORKER_FINALIZE_RETRIES", 2)
# Characters of raw step evidence (the tool/skill output each worker gathered)
# carried into the synthesizer's context, shared across all steps of a plan.
# A worker's prose summary is a lossy channel: whatever it omits is gone, since
# nothing else crosses the step boundary. Passing the underlying evidence too
# means the synthesizer can still answer when a summary comes back thin. Set 0
# to send summaries only (the pre-existing behavior).
CHAT_ORCHESTRATOR_SYNTHESIS_EVIDENCE_MAX_CHARS = int_env("CHAT_ORCHESTRATOR_SYNTHESIS_EVIDENCE_MAX_CHARS", 12_000)
# How much of one step's *output* the synthesizer is shown. A guard against a
# single enormous step crowding the rest, not the real bound: the request is
# fitted to the model's window afterwards. Was an unnamed 4,000 that cut a
# measured reachability verdict off its finding, so it is both larger and
# middle-truncating now -- a step's conclusion is at its end (AGT-037).
CHAT_ORCHESTRATOR_SYNTHESIS_STEP_MAX_CHARS = int_env("CHAT_ORCHESTRATOR_SYNTHESIS_STEP_MAX_CHARS", 12_000)
# Characters of earlier conversation given to the planner, so a follow-up whose
# subject is a back-reference ("cross-check that", "which of those findings")
# can be resolved into self-contained step goals. The orchestrated path is
# otherwise built only from the latest user message, which leaves such a request
# with no referent anywhere in the run. The planner makes one call per turn, so
# this is charged once.
CHAT_ORCHESTRATOR_PLANNER_CONTEXT_MAX_CHARS = int_env("CHAT_ORCHESTRATOR_PLANNER_CONTEXT_MAX_CHARS", 6_000)
# The same conversation given to each sub-agent worker, for resolving references
# in its step goal. Deliberately much tighter than the planner's: workers run in
# parallel and each runs its own multi-call loop, so this is charged per step
# per call, and a worker handed the whole transcript drifts toward answering the
# user's overall question instead of its own step. Set 0 to restore strict
# worker isolation (the pre-existing behavior).
CHAT_ORCHESTRATOR_WORKER_CONTEXT_MAX_CHARS = int_env("CHAT_ORCHESTRATOR_WORKER_CONTEXT_MAX_CHARS", 2_000)
# Per-turn chat orchestrator budget shared by interactive and automated runs.
# The reserve is unavailable to normal planning/worker calls and is released
# only for final summaries/synthesis.
# A zero token or cost limit disables that dimension; the LLM-call ceiling
# remains an emergency loop guard.
#
# **A run is budgeted in cost.** CHAT_RUN_COST_BUDGET_USD below is the limit to
# tune; this token ceiling is the backstop for a run whose model LiteLLM cannot
# price. 0 (the default) derives it: no token ceiling at all when a cost budget
# is set and the model is priced -- cost is then the only bound needed -- and
# CHAT_RUN_UNPRICED_TOKEN_BUDGET when it is not (AGT-022). Set a positive value
# to bound runs by tokens instead.
CHAT_RUN_TOKEN_BUDGET = int_env("CHAT_RUN_TOKEN_BUDGET", 0)
# The backstop that applies when a cost budget is configured but the model's
# price is unknown, so cost can never accrue and never bind. Sized as a run that
# has plainly gone wrong rather than as a budget: a priced run of this length
# costs $0.25 on a cheap model and $30 on a frontier one, which is why it cannot
# also serve as the spend limit.
CHAT_RUN_UNPRICED_TOKEN_BUDGET = int_env("CHAT_RUN_UNPRICED_TOKEN_BUDGET", 2_000_000)
# Estimated provider spend one run may reach, in USD. This is the budget a run
# is meant to be tuned on (AGT-021, AGT-022): it bounds the run, and a share of
# it bounds each plan step. Priced per call from LiteLLM's model data,
# cache-aware on commit. Set 0 to disable the dimension -- required for a
# gateway or custom model whose pricing LiteLLM does not know, since an unpriced
# run would otherwise never charge against it, leaving CHAT_RUN_TOKEN_BUDGET as
# the only guard.
CHAT_RUN_COST_BUDGET_USD = float_env("CHAT_RUN_COST_BUDGET_USD", 2.0)
CHAT_RUN_RESERVE_PERCENT = int_env("CHAT_RUN_RESERVE_PERCENT", 20)
CHAT_RUN_SOFT_LIMIT_PERCENT = int_env("CHAT_RUN_SOFT_LIMIT_PERCENT", 75)
# Emergency loop guard on the number of LLM calls one run may make. 0 (the
# default) derives it from the plan -- a fixed count is a bound on plan size
# wearing a safety limit's clothes, and a plan grows when a step expands
# (AGT-024). Set a positive value to pin it, or set both this and
# CHAT_RUN_LLM_CALLS_PER_STEP to 0 to disable the dimension.
CHAT_RUN_MAX_LLM_CALLS = int_env("CHAT_RUN_MAX_LLM_CALLS", 0)
# Calls one plan step may make, for that derivation: its own loop, whatever it
# delegates to, its summary pass, and the verifier's look at it, across retries.
# Deliberately far above what work costs rather than near it: spend is bounded by
# cost and repetition by loop detection (AGT-017), so reaching this should itself
# be evidence of pathology. A delegating step was measured at ~20 calls, most of
# them its sub-agent's, which is why 24 was not headroom -- it was the median
# (AGT-030).
CHAT_RUN_LLM_CALLS_PER_STEP = int_env("CHAT_RUN_LLM_CALLS_PER_STEP", 96)
# Tightens the figure above for a model LiteLLM cannot price. Cost never accrues
# there, so the call ceiling is the last guard rather than a backstop -- the same
# split CHAT_RUN_UNPRICED_TOKEN_BUDGET makes for tokens (AGT-030). It only ever
# lowers the ceiling: zeroing CHAT_RUN_LLM_CALLS_PER_STEP still disables the
# dimension outright.
CHAT_RUN_UNPRICED_LLM_CALLS_PER_STEP = int_env("CHAT_RUN_UNPRICED_LLM_CALLS_PER_STEP", 24)
# Output tokens assumed for a call whose kind has not been seen yet. Every
# later call of that kind is reserved from what it was observed to emit
# instead (AGT-021). Raise it if cold-start calls on your model are large.
CHAT_BUDGET_OUTPUT_ESTIMATE_TOKENS = int_env("CHAT_BUDGET_OUTPUT_ESTIMATE_TOKENS", 4_096)
# Multiple of the observed average a reservation carries, covering a call that
# runs longer than the last one. Reservations are bounded by the model's output
# ceiling regardless.
CHAT_BUDGET_OUTPUT_ESTIMATE_SAFETY = float_env("CHAT_BUDGET_OUTPUT_ESTIMATE_SAFETY", 1.5)
# How long a call waits when the run has budget left but it is reserved by calls
# still in flight. Concurrency throttles itself for up to this long instead of
# failing; committed spend over a limit still stops the run immediately. 0 fails
# fast (AGT-021).
CHAT_BUDGET_CONTENTION_WAIT_SECONDS = float_env("CHAT_BUDGET_CONTENTION_WAIT_SECONDS", 30.0)
# Tracing. Off unless an OTLP endpoint is set. Spans cover the turn, its
# dispatch batches, each plan step and every model call, and carry the token,
# cost and stop-reason figures the run already computes -- the one view that
# spans the web service, the turn activity and the step activities it fans out
# to. Any OTLP/HTTP collector works; LangSmith is one such endpoint
# (https://<host>/otel/v1/traces with an x-api-key header), not a dependency.
TELEMETRY_ENABLED = bool_env("TELEMETRY_ENABLED", True)
TELEMETRY_OTLP_ENDPOINT = str_env("TELEMETRY_OTLP_ENDPOINT", "")
# Comma-separated k=v pairs, for the collector's authentication.
TELEMETRY_OTLP_HEADERS = str_env("TELEMETRY_OTLP_HEADERS", "")
TELEMETRY_SERVICE_NAME = str_env("TELEMETRY_SERVICE_NAME", "seizu")
# Whether spans carry model results and tool input/output. Off by default: a
# trace of this system contains graph rows and the user's own words, and
# exporting it sends them wherever the collector is. Timings and token counts
# do not.
TELEMETRY_RECORD_CONTENT = bool_env("TELEMETRY_RECORD_CONTENT", False)
# Prompts are both larger and more sensitive than results, so they have their
# own opt-in. This includes system prompts, model input messages, and rendered
# skill bodies.
TELEMETRY_RECORD_PROMPTS = bool_env("TELEMETRY_RECORD_PROMPTS", False)
# Maximum characters stored in any one content-bearing span attribute. Set to 0
# to record no content even when one of the content switches is enabled.
TELEMETRY_CONTENT_MAX_CHARS = int_env("TELEMETRY_CONTENT_MAX_CHARS", 20_000)

# Optional role-specific models. Empty values inherit CHAT_LLM_MODEL. The
# economy model is selected for read-only worker/synthesis calls after the run
# crosses its soft budget limit.
CHAT_LLM_PLANNER_MODEL = str_env("CHAT_LLM_PLANNER_MODEL", "")
# The router only classifies a turn, so it does not need the planner's model.
# Empty inherits CHAT_LLM_PLANNER_MODEL, which is where it used to live.
CHAT_LLM_ROUTER_MODEL = str_env("CHAT_LLM_ROUTER_MODEL", "")
CHAT_LLM_WORKER_MODEL = str_env("CHAT_LLM_WORKER_MODEL", "")
CHAT_LLM_WORKER_SUMMARY_MODEL = str_env("CHAT_LLM_WORKER_SUMMARY_MODEL", "")
CHAT_LLM_VERIFIER_MODEL = str_env("CHAT_LLM_VERIFIER_MODEL", "")
CHAT_LLM_SYNTHESIZER_MODEL = str_env("CHAT_LLM_SYNTHESIZER_MODEL", "")
CHAT_LLM_ECONOMY_MODEL = str_env("CHAT_LLM_ECONOMY_MODEL", "")

# Standard provider API key env vars. These are intentionally not exposed via
# GET /api/v1/config.
OPENAI_API_KEY = str_env("OPENAI_API_KEY", "")
ANTHROPIC_API_KEY = str_env("ANTHROPIC_API_KEY", "")
GEMINI_API_KEY = str_env("GEMINI_API_KEY", "")
GOOGLE_API_KEY = str_env("GOOGLE_API_KEY", "")
DEEPSEEK_API_KEY = str_env("DEEPSEEK_API_KEY", "")

# PostgreSQL connection URL used for LangGraph chat checkpoints. Defaults
# to SQL_DATABASE_URL so SQL-backed deployments can share one database. Keep
# credentials separate using the settings below; credential-bearing URLs remain
# supported for backward compatibility.
# The LangGraph PostgreSQL checkpointer requires PostgreSQL; SQLite/MySQL URLs
# supported by the report store are not valid here.
CHAT_CHECKPOINT_DATABASE_URL = str_env("CHAT_CHECKPOINT_DATABASE_URL", "") or SQL_DATABASE_URL
# Optional checkpoint-specific credentials. Empty values inherit the main SQL
# credentials, allowing one secret to be shared or independently overridden.
CHAT_CHECKPOINT_DATABASE_USER = str_env("CHAT_CHECKPOINT_DATABASE_USER", "") or SQL_DATABASE_USER
CHAT_CHECKPOINT_DATABASE_PASSWORD = str_env("CHAT_CHECKPOINT_DATABASE_PASSWORD", "") or SQL_DATABASE_PASSWORD
# Per-process async PostgreSQL connection pool bounds for chat checkpoints.
CHAT_CHECKPOINT_DATABASE_POOL_MIN_SIZE = int_env("CHAT_CHECKPOINT_DATABASE_POOL_MIN_SIZE", 1)
CHAT_CHECKPOINT_DATABASE_POOL_MAX_SIZE = int_env("CHAT_CHECKPOINT_DATABASE_POOL_MAX_SIZE", 10)
# When true, create/migrate the LangGraph checkpoint schema at startup.
CHAT_CHECKPOINT_CREATE_TABLE = bool_env("CHAT_CHECKPOINT_CREATE_TABLE", False)
# Maximum persisted LangGraph messages per chat thread. Older turns are removed
# from checkpoint state after each non-ephemeral turn.
CHAT_MAX_PERSISTED_MESSAGES = int_env("CHAT_MAX_PERSISTED_MESSAGES", 200)
# Default number of messages returned by GET /api/v1/chat/history.
CHAT_HISTORY_LIMIT = int_env("CHAT_HISTORY_LIMIT", 100)
# Maximum rows returned to chat from a single MCP tool call. Normal MCP calls are
# unaffected; this caps model/UI context growth on the chat path.
CHAT_TOOL_RESULT_MAX_ROWS = int_env("CHAT_TOOL_RESULT_MAX_ROWS", 100)
# Maximum serialized bytes returned to chat from a single MCP tool call.
CHAT_TOOL_RESULT_MAX_BYTES = int_env("CHAT_TOOL_RESULT_MAX_BYTES", 200_000)
# Bounds for a normal (non-chat) MCP tool call. Separate from the chat caps
# above, which exist to protect a model's context and are far tighter: an
# external MCP client is not a model context and has never been limited by one.
# These exist so the server has a finite bound at all -- a broad query is
# otherwise materialized in full before anything can trim it -- and are set well
# above what any chat turn permits. A result that hits them is returned
# truncated with a marker rather than failing.
MCP_TOOL_RESULT_MAX_ROWS = int_env("MCP_TOOL_RESULT_MAX_ROWS", 50_000)
MCP_TOOL_RESULT_MAX_BYTES = int_env("MCP_TOOL_RESULT_MAX_BYTES", 25_000_000)

# Maximum lifetime for an approved or denied mutating-action confirmation.
ACTION_CONFIRMATION_TTL_SECONDS = int_env("ACTION_CONFIRMATION_TTL_SECONDS", 1800)
# Extra prompts after a denial of an identical action; 0 keeps denials sticky.
ACTION_CONFIRMATION_DENIAL_RETRIES = max(0, int_env("ACTION_CONFIRMATION_DENIAL_RETRIES", 1))
# Live denials per user/source/session that stop further prompts; minimum 1.
ACTION_CONFIRMATION_SESSION_DENIAL_LIMIT = max(1, int_env("ACTION_CONFIRMATION_SESSION_DENIAL_LIMIT", 5))

# How an MCP client is asked to approve a mutating action.
#   url  - the client shows a link to Seizu's confirmation page and the person
#          decides there, signed in as themselves. The client cannot approve on
#          their behalf, so this is the default.
#   form - the client renders an in-client dialog and reports the decision back.
#          One round trip fewer, but the approval is only as trustworthy as the
#          client, which may answer without asking anyone (AGT-051).
#   permission - form for callers holding chat:bypass_permissions, url for the
#          rest. A caller already trusted to skip confirmations is trusted to
#          answer one in its own client.
#   off  - never elicit; return the confirmation payload and its URL as content.
# A client that cannot do the configured mode gets "off" behavior rather than
# the other mode.
MCP_CONFIRMATION_ELICITATION_MODE = str_env("MCP_CONFIRMATION_ELICITATION_MODE", "url")

# How long a finished chat turn's event log stays replayable. This is the window
# a client has to reconnect and replay a turn; it is not conversation history
# (that lives in the checkpoint), so it can be short.
CHAT_TURN_RETENTION_SECONDS = int_env("CHAT_TURN_RETENTION_SECONDS", 600)
# Target added latency for flushing and reading stream batches. The idle poll
# ceiling is derived from it; the two sides cannot be tuned into disagreement.
CHAT_TURN_STREAM_LATENCY_MS = int_env("CHAT_TURN_STREAM_LATENCY_MS", 200)
# How long one interactive turn may run before its workflow gives up. The
# activity gets this plus a margin; a turn that hits it is recorded as failed
# rather than left running. It is also what bounds a *running* turn's lease --
# see ``chat_turn_lease_expiry``.
CHAT_TURN_TIMEOUT_SECONDS = int_env("CHAT_TURN_TIMEOUT_SECONDS", 900)

# Optional public browser origin used when MCP clients need to show a user an
# approval URL. When unset, Seizu derives the origin from MCP_RESOURCE_URL.
# Graph sync also writes it, as set, onto its SeizuInstance node (Temporal worker).
SEIZU_PUBLIC_URL = str_env("SEIZU_PUBLIC_URL", "")

# The JWT claim that contains the user's Seizu role name.
# Configure your OIDC provider to embed the role (e.g. "seizu-admin") directly
# as a claim in the token. Common claim names: "seizu_role", "role".
RBAC_ROLE_CLAIM = str_env("RBAC_ROLE_CLAIM", "seizu_role")

# Default role assigned when a user's JWT has no RBAC_ROLE_CLAIM.
# Set to "" to deny access to users without an explicit role claim.
# Valid values: "seizu-viewer", "seizu-editor", "seizu-admin", or any user-defined role name.
RBAC_DEFAULT_ROLE = str_env("RBAC_DEFAULT_ROLE", "seizu-viewer")

# Whether to enable the MCP server at /api/v1/mcp.
MCP_ENABLED = bool_env("MCP_ENABLED", True)

# Which built-in MCP tool groups are exposed.
# Unset or empty → all groups enabled (default).
# "none"         → all built-in groups disabled (user-defined toolsets unaffected).
# Comma-separated list (e.g. "graph,reports") → only those groups.
# Known groups: graph, plugins, reports, roles, sandbox, scheduled_queries, skillsets, spaces, toolsets.
# Note: the sandbox group is chat-only (never exposed via the MCP server endpoint
# regardless of this setting) and also requires SANDBOX_ENABLED=true.
MCP_ENABLED_BUILTINS = list_env("MCP_ENABLED_BUILTINS", [])

# External MCP servers reached through an identity-aware proxy. JSON array; see
# docs/root/install/external-mcp.md. Parsing at startup makes malformed security
# mappings a configuration error rather than silently dropping a proxy.
MCP_EXTERNAL_ENABLED = bool_env("MCP_EXTERNAL_ENABLED", False)
# Interactive MCP forms and URL completion; each proxy also opts in.
MCP_EXTERNAL_ELICITATION_ENABLED = bool_env("MCP_EXTERNAL_ELICITATION_ENABLED", False)
# Pending and answered input lifetime in seconds, clamped to 1–86400.
CHAT_ELICITATION_TTL_SECONDS = max(1, min(86400, int_env("CHAT_ELICITATION_TTL_SECONDS", 3600)))
# Maximum form fields, clamped to 1–32.
CHAT_ELICITATION_MAX_FIELDS = max(1, min(32, int_env("CHAT_ELICITATION_MAX_FIELDS", 32)))
# Entries may acquire M2M tokens through client_credentials or use a shared
# token_env. auth_mode user_oauth sends each user's own token, connected from
# Chat Connections; it and user_authorization enable per-owner gateway status
# and recovery. The gateway owns upstream grants (AGT-059).
_MCP_EXTERNAL_CONFIGURED_PROXIES = parse_external_mcp_proxies(str_env("MCP_EXTERNAL_PROXIES", ""))
MCP_EXTERNAL_PROXIES = _MCP_EXTERNAL_CONFIGURED_PROXIES if MCP_EXTERNAL_ENABLED else []
# How a portable plugin's logical MCP dependency (`mcp:<server>/<tool>`) binds to
# a configured proxy. Seizu only ever connects to its own proxies, never to the
# endpoint a package names, so the URL in mcp.json is documentation rather than
# an address -- which is why the default ignores it and matches on server name.
#   none   (default) ignore the package URL; use the equally named proxy.
#   lax    prefer a proxy that declares the URL, else the equally named proxy.
#   strict require a proxy that declares the URL in MCP_EXTERNAL_PROXIES.
# Choose strict only where package-declared endpoints are themselves trusted
# configuration and a name collision between proxies would be a real risk.
MCP_EXTERNAL_PLUGIN_URL_MATCH_MODE = _external_plugin_url_match_mode_from_env()

# How long a proxy's discovered tool listing may be reused across turns, per
# user. Discovery costs a transport, an initialize and a paginated tools/list
# per proxy, and one turn asks for the same answer several times -- that
# duplication is always removed, within the turn, regardless of this setting.
# This is the cross-turn layer, which can be stale: a tool the user has just
# lost stays listed, and one they have just gained stays hidden, until it
# expires. Neither is an authorization decision (the call is still checked), but
# both are visible, so 0 = off is the default. Cleared for a user whenever an
# upstream refuses their identity.
MCP_EXTERNAL_DISCOVERY_TTL_SECONDS = int_env("MCP_EXTERNAL_DISCOVERY_TTL_SECONDS", 0)

# PEM file of additional certificate authorities trusted for external MCP
# proxies and their OAuth endpoints, on top of the system trust store (which
# stays trusted). For gateways with a private CA, such as the local Pomerium
# dev gateway. Empty: the system trust store only. A missing or unreadable file
# fails every external MCP connection with an error naming this setting.
MCP_EXTERNAL_CA_FILE = str_env("MCP_EXTERNAL_CA_FILE", "")

# Redirect URI for user_oauth connections: the absolute, browser-facing address
# of /api/v1/chat/connections/oauth/callback (a path prefix added by a proxy is
# allowed). Required for user_oauth: it is registered with each gateway and
# receives the authorization code, so it is never derived from a request. Empty
# or invalid: connecting fails and the error log names this setting. A dynamic
# registration is made per redirect URI.
MCP_EXTERNAL_OAUTH_REDIRECT_URI = str_env("MCP_EXTERNAL_OAUTH_REDIRECT_URI", "")

# Fully namespaced external tools that always require confirmation, regardless
# of remote MCP annotations or a proxy's fallback policy.
MCP_EXTERNAL_CONFIRMATION_REQUIRED_TOOLS = list_env("MCP_EXTERNAL_CONFIRMATION_REQUIRED_TOOLS", [])
# Retries for an external tool call the upstream refused as rate-limited. The
# refusal names its own delay ("Retry after 44s") and Seizu waits that long, so
# these bound how much waiting a single call may do, not how long it waits.
# 0 disables retrying and hands the refusal straight to the agent.
MCP_EXTERNAL_RATE_LIMIT_RETRIES = int_env("MCP_EXTERNAL_RATE_LIMIT_RETRIES", 2)
# Longest delay worth honouring. Past this the call returns the refusal instead:
# a sub-agent's whole delegation is bounded by SANDBOX_TIMEOUT_SECONDS, and one
# tool call must not spend it sleeping.
MCP_EXTERNAL_RATE_LIMIT_MAX_WAIT_SECONDS = int_env("MCP_EXTERNAL_RATE_LIMIT_MAX_WAIT_SECONDS", 60)
# Used when the upstream says it is rate-limited but names no delay.
MCP_EXTERNAL_RATE_LIMIT_DEFAULT_WAIT_SECONDS = int_env("MCP_EXTERNAL_RATE_LIMIT_DEFAULT_WAIT_SECONDS", 5)

# ---------------------------------------------------------------------------
# Sandbox delegation (sandbox__delegate chat tool)
# ---------------------------------------------------------------------------

# Identifies this installation in the metadata of every sandbox it creates, and
# is the only ownership claim the reaper acts on. Set it whenever the sandbox
# credentials are shared with another Seizu installation (production and
# staging on one E2B account, say) -- deployments that leave it unset share one
# bucket and can therefore collect each other's sandboxes. Graph sync keys every
# node it writes by it too, so set it whenever installations share a Neo4j
# graph; changing it leaves the nodes written under the old id in the graph.
SEIZU_DEPLOYMENT_ID = str_env("SEIZU_DEPLOYMENT_ID", "")

# Set to true to enable the sandbox__delegate tool in the chat agent.
# Requires SANDBOX_API_KEY when using E2B (https://e2b.dev).
# For self-hosted sandboxes (e.g. OpenKruise Agents), set SANDBOX_DOMAIN to
# the sandbox service hostname — the E2B-compatible API is used in both cases.
SANDBOX_ENABLED = bool_env("SANDBOX_ENABLED", False)

# Which provider runs sandboxes: "e2b" (E2B cloud, or an E2B-compatible
# self-hosted service via SANDBOX_DOMAIN) or "bedrock" (Amazon Bedrock AgentCore
# Runtime, configured by the SANDBOX_BEDROCK_* settings below). CVE remediation
# follows it unless SANDBOX_AGENT_SANDBOX_PROVIDER says otherwise, and on
# bedrock runs on a runtime of its own (SANDBOX_AGENT_BEDROCK_*).
# See docs/root/install/sandbox.md#providers.
SANDBOX_PROVIDER = str_env("SANDBOX_PROVIDER", "e2b").strip().lower()

# Hostname of the sandbox API (no scheme, no trailing slash).
# Empty → E2B's default cloud endpoint.
# For OpenKruise Agents: set to your cluster's sandbox ingress hostname.
SANDBOX_DOMAIN = str_env("SANDBOX_DOMAIN", "")

# API key for the sandbox service.  Required when using E2B.
# Leave empty for self-hosted deployments that use internal auth.
SANDBOX_API_KEY = str_env("SANDBOX_API_KEY", "")

# Allow sandboxes to make outbound internet connections.
# Defaults to false: sandboxes are network-isolated from the public internet.
# Set to true only when the task explicitly requires external network access
# (e.g. fetching a URL, cloning a public repo).
SANDBOX_ALLOW_INTERNET = bool_env("SANDBOX_ALLOW_INTERNET", False)

# Hard timeout for a single sandbox__delegate invocation (seconds).
SANDBOX_TIMEOUT_SECONDS = int_env("SANDBOX_TIMEOUT_SECONDS", 120)

# Tools bound to every sandbox delegation regardless of progressive disclosure,
# because "fetch some data" is what a sub-agent is for and the default set is
# what that means when no specific tool has been named.
#
# These bypass *disclosure*, not RBAC: each is intersected with the caller's
# permitted tools, so a role without query:execute gets none of them. Set empty
# to bind nothing up front and route even graph access through a skill (or
# through the delegating model naming `tools`) -- at the cost of a discovery
# round trip on the most ordinary thing a delegation does. See SBX-003 in
# docs/root/dev/decisions/sandbox.md.
SANDBOX_CORE_TOOLS = _core_tools_from_env()

# Maximum bytes of sandbox agent output returned to the outer chat agent.
SANDBOX_MAX_OUTPUT_BYTES = int_env("SANDBOX_MAX_OUTPUT_BYTES", 50_000)

# How long one Agent Plugin script may run inside the sandbox before it is
# killed. Bounds a single sandbox__run_script call, not the turn around it.
SANDBOX_SCRIPT_TIMEOUT_SECONDS = int_env("SANDBOX_SCRIPT_TIMEOUT_SECONDS", 60)
# Whether the chat agent may use the conversation's sandbox directly, rather
# than only through sandbox__delegate. Five more always-disclosed tools cost
# schema tokens on every call; what they buy is a single round trip where a
# delegation would pay for a sub-agent's whole loop, and a way to put a file in
# the sandbox for later delegations to read (SBX-016). They grant nothing
# sandbox__delegate does not already grant.
SANDBOX_DIRECT_TOOLS_ENABLED = bool_env("SANDBOX_DIRECT_TOOLS_ENABLED", True)
# Caps for a sub-agent tool result written to a sandbox file rather than
# returned. Far larger than the in-context caps because the context window they
# protect is not involved: the agent computes over the file with run_python and
# never reads the rows itself. Still finite -- write_file takes a string, so the
# whole result materializes in the Seizu process before reaching the sandbox,
# and an unbounded query would be a memory event here rather than there.
#
# Bytes of a file the sub-agent may pull into context. Above 0 the agent gets
# preview_file (files at or under this size whole; larger ones shape plus the
# beginning). At 0 it gets read_file, capped at SANDBOX_MAX_OUTPUT_BYTES.
# On by default as a design choice with no measured effect either way -- see
# SBX-002 in docs/root/dev/decisions/sandbox.md.
SANDBOX_PREVIEW_MAX_BYTES = int_env("SANDBOX_PREVIEW_MAX_BYTES", 2_000)

# Lifetime of the sandbox shared by a turn's delegations. Longer than
# SANDBOX_TIMEOUT_SECONDS (which bounds one delegation) because the sandbox has
# to outlive a whole turn; the provider would otherwise reap it mid-turn.
SANDBOX_SESSION_TIMEOUT_SECONDS = int_env("SANDBOX_SESSION_TIMEOUT_SECONDS", 1_800)
# Suspend the sandbox between turns instead of destroying it, and resume it on
# the next turn of the same thread, so a follow-up turn reads files earlier
# turns wrote instead of re-running their queries. Pausing keeps only the
# full VM state including memory (keep_memory=True), so untrusted processes DO
# survive into the next turn of that thread -- accepted deliberately, because
# filesystem-only suspension leaves the code interpreter dead. See SBX-005.
#
# A thread the user abandons rather than deletes leaves its sandbox suspended;
# SANDBOX_REAP_* below is what reclaims those. Set false to opt out of
# persistence entirely.
SANDBOX_SESSION_PERSIST = bool_env("SANDBOX_SESSION_PERSIST", True)

# Retire chat sessions nobody has come back to, destroying the suspended
# sandbox each one holds along with it. THIS DELETES CHAT HISTORY: a session
# untouched for CHAT_SESSION_REAP_IDLE_SECONDS is removed, transcript included.
# A sandbox belongs to its thread for as long as the thread exists, so the
# session is the unit -- reaping the sandbox alone would leave a conversation
# whose accumulated files silently vanished.
#
# OFF by default, and deliberately so: retention is a policy an operator
# chooses, not something an upgrade should decide for them. Turning it on is
# what starts deleting; check CHAT_SESSION_REAP_IDLE_SECONDS first, because the
# first sweep after it goes on collects everything already past the threshold.
#
# Runs as a Temporal Schedule (fixed id, SKIP overlap), so a deployment without
# a Temporal worker does not reap. See SBX-011 in
# docs/root/dev/decisions/sandbox.md.
CHAT_SESSION_REAP_ENABLED = bool_env("CHAT_SESSION_REAP_ENABLED", False)
# How long a session may sit untouched before it is retired, measured from its
# last update (not its creation), so an active conversation is never at risk.
# 0 (or less) disables reaping entirely. Default 30 days.
CHAT_SESSION_REAP_IDLE_SECONDS = int_env("CHAT_SESSION_REAP_IDLE_SECONDS", 2_592_000)
# Interval between sweeps.
CHAT_SESSION_REAP_INTERVAL_SECONDS = int_env("CHAT_SESSION_REAP_INTERVAL_SECONDS", 3_600)
# Also collect suspended sandboxes tagged for another deployment, or not tagged
# at all. Off by default: the provider listing is account-wide, so those may
# belong to a sibling installation, another tool, or a person. Turn it on only
# when these credentials are this deployment's alone -- it is also how sandboxes
# created before tagging existed get cleaned up.
SANDBOX_REAP_UNTAGGED = bool_env("SANDBOX_REAP_UNTAGGED", False)
# How much a single delegation may return to the sub-agent *inline* before the
# rest is written to files instead. Cumulative, and in tokens, because the
# per-call bounds above cannot catch the shape that actually exhausts a step: a
# reachability review made 90 GitHub calls of a few KB each -- every one under
# the per-call trigger, 1.1M tokens in total, one receipt written. Set 0 to
# disable and keep only the per-call triggers.
SANDBOX_INLINE_RESULT_BUDGET_TOKENS = int_env("SANDBOX_INLINE_RESULT_BUDGET_TOKENS", 60_000)
# Consecutive already-answered calls before a delegation is told, in terms it
# can act on, that there is nothing further to get and it should report what it
# has. The per-call note says one call was pointless; a run of them says the
# task is (AGT-017).
SANDBOX_STUCK_REPEAT_LIMIT = int_env("SANDBOX_STUCK_REPEAT_LIMIT", 3)
SANDBOX_FILE_RESULT_MAX_ROWS = int_env("SANDBOX_FILE_RESULT_MAX_ROWS", 50_000)
SANDBOX_FILE_RESULT_MAX_BYTES = int_env("SANDBOX_FILE_RESULT_MAX_BYTES", 10_000_000)

# LiteLLM model id for the sandbox subagent. Empty inherits the worker model,
# then CHAT_LLM_MODEL.
# Example: "anthropic/claude-haiku-4-5-20251001" for a cheaper inner agent.
SANDBOX_LLM_MODEL = str_env("SANDBOX_LLM_MODEL", "")

# --- Amazon Bedrock AgentCore Runtime (SANDBOX_PROVIDER=bedrock) ---
# The container image the sandbox runtime runs: an ECR URI for a linux/arm64
# image implementing the seizu-sandbox/1 protocol
# (docs/root/dev/sandbox-image-protocol.md). Required unless
# SANDBOX_BEDROCK_MANAGE_RUNTIME is false. Changing it updates the runtime, and
# in "session" storage mode that erases every conversation's sandbox files.
SANDBOX_BEDROCK_IMAGE = str_env("SANDBOX_BEDROCK_IMAGE", "")
# IAM role the runtime runs as. Code inside the sandbox can read this role's
# credentials, so grant it only ECR pull and CloudWatch Logs (plus the scoped S3
# access "s3" storage needs). Required unless SANDBOX_BEDROCK_MANAGE_RUNTIME is
# false.
SANDBOX_BEDROCK_ROLE_ARN = str_env("SANDBOX_BEDROCK_ROLE_ARN", "")
# Comma-separated subnet and security-group ids. Setting both runs the runtime
# in VPC mode -- use private subnets without a NAT gateway to keep sandboxes off
# the internet. Leaving both empty runs it in PUBLIC mode, which has internet
# access and is refused unless SANDBOX_ALLOW_INTERNET is true. Ignored when
# SANDBOX_BEDROCK_MANAGE_RUNTIME is false: the runtime's own network
# configuration applies.
SANDBOX_BEDROCK_SUBNETS = [v.strip() for v in list_env("SANDBOX_BEDROCK_SUBNETS", []) if v.strip()]
SANDBOX_BEDROCK_SECURITY_GROUPS = [v.strip() for v in list_env("SANDBOX_BEDROCK_SECURITY_GROUPS", []) if v.strip()]
# Name of the AgentCore runtime. Empty derives "seizu_sandbox_<deployment id>".
# Letters, digits and underscores only, starting with a letter, at most 48.
SANDBOX_BEDROCK_RUNTIME_NAME = str_env("SANDBOX_BEDROCK_RUNTIME_NAME", "")
# ARN of a runtime an operator manages (SANDBOX_BEDROCK_MANAGE_RUNTIME=false).
# Set, Seizu reads that runtime directly instead of finding it by name, so it
# needs no bedrock-agentcore:ListAgentRuntimes, which cannot be scoped to one
# runtime. Its region must be SANDBOX_BEDROCK_REGION's, when that is set.
# Example: "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/seizu_sandbox_prod-a1B2c3D4e5"
SANDBOX_BEDROCK_RUNTIME_ARN = str_env("SANDBOX_BEDROCK_RUNTIME_ARN", "").strip()
# AWS region of the runtime. Empty uses the default AWS region configuration.
SANDBOX_BEDROCK_REGION = str_env("SANDBOX_BEDROCK_REGION", "")
# Runtime endpoint invoked. DEFAULT follows the runtime's latest version; an
# endpoint an operator creates serves the version it is pinned to, so moving it
# rolls a new image out without restarting Seizu.
SANDBOX_BEDROCK_QUALIFIER = str_env("SANDBOX_BEDROCK_QUALIFIER", "DEFAULT")
# Whether Seizu creates and updates the runtime from these settings. The
# Temporal worker does it at startup; web processes only look the runtime up.
# false: an operator manages the runtime (found by SANDBOX_BEDROCK_RUNTIME_ARN,
# else by SANDBOX_BEDROCK_RUNTIME_NAME), and Seizu only reads it: it checks
# that the version SANDBOX_BEDROCK_QUALIFIER serves mounts the workspace these
# storage settings describe, and refuses sandboxes until it does. Seizu then
# needs no permission to create, update or delete runtimes.
SANDBOX_BEDROCK_MANAGE_RUNTIME = bool_env("SANDBOX_BEDROCK_MANAGE_RUNTIME", True)
# Where sandbox files persist between turns:
# - "session": AgentCore managed session storage. 1 GB per conversation, erased
#   after 14 days without use and whenever the runtime is updated.
# - "s3": an S3 bucket mounted per conversation (SANDBOX_BEDROCK_S3_*). Kept
#   until deleted (use a bucket lifecycle rule for retention), survives runtime
#   updates, but has object semantics: no append, rename or symlink.
SANDBOX_BEDROCK_STORAGE = str_env("SANDBOX_BEDROCK_STORAGE", "session").strip().lower()
# Bucket for "s3" storage. Each conversation's sandbox is mounted from
# <bucket>/<prefix>/<session id>/. Seizu itself needs s3:ListBucket, GetObject
# and DeleteObject on the prefix, to delete and reap sandboxes.
SANDBOX_BEDROCK_S3_BUCKET = str_env("SANDBOX_BEDROCK_S3_BUCKET", "")
# Key prefix for "s3" storage. Empty derives "seizu-sandbox/<deployment id>".
SANDBOX_BEDROCK_S3_PREFIX = str_env("SANDBOX_BEDROCK_S3_PREFIX", "")
# Account id that must own the bucket, and the bucket's region. Empty means the
# runtime's own account and region.
SANDBOX_BEDROCK_S3_BUCKET_OWNER = str_env("SANDBOX_BEDROCK_S3_BUCKET_OWNER", "")
SANDBOX_BEDROCK_S3_BUCKET_REGION = str_env("SANDBOX_BEDROCK_S3_BUCKET_REGION", "")
# Longest a sandbox session may run before AgentCore stops it, in seconds
# (60-28800). Its idle timeout is SANDBOX_SESSION_TIMEOUT_SECONDS. A stopped
# session keeps its files; only running processes and Python state are lost.
SANDBOX_BEDROCK_MAX_LIFETIME_SECONDS = int_env("SANDBOX_BEDROCK_MAX_LIFETIME_SECONDS", 28_800)

_SANDBOX_PROVIDERS = frozenset({"e2b", "bedrock"})
_SANDBOX_BEDROCK_STORAGE_MODES = frozenset({"session", "s3"})
_SANDBOX_BEDROCK_RUNTIME_ARN_RE = re.compile(
    r"^arn:aws(-[^:]+)?:bedrock-agentcore:(?P<region>[a-z0-9-]+):\d{12}:runtime/(?P<id>[A-Za-z][A-Za-z0-9_]{0,47}-[A-Za-z0-9]{10})$"
)


def sandbox_configuration_errors() -> list[str]:
    """Every reason the sandbox settings cannot work together, or ``[]``.

    Checked only when the sandbox is enabled: a disabled sandbox is never opened,
    so a half-written provider configuration there is not an error.
    """
    if not SANDBOX_ENABLED:
        return []
    if SANDBOX_PROVIDER not in _SANDBOX_PROVIDERS:
        return [f"SANDBOX_PROVIDER must be one of: {', '.join(sorted(_SANDBOX_PROVIDERS))}"]
    if SANDBOX_PROVIDER != "bedrock":
        return []
    errors: list[str] = []
    if SANDBOX_BEDROCK_STORAGE not in _SANDBOX_BEDROCK_STORAGE_MODES:
        errors.append(f"SANDBOX_BEDROCK_STORAGE must be one of: {', '.join(sorted(_SANDBOX_BEDROCK_STORAGE_MODES))}")
    if SANDBOX_BEDROCK_STORAGE == "s3" and not SANDBOX_BEDROCK_S3_BUCKET:
        errors.append("SANDBOX_BEDROCK_STORAGE=s3 requires SANDBOX_BEDROCK_S3_BUCKET")
    if SANDBOX_BEDROCK_RUNTIME_ARN:
        match = _SANDBOX_BEDROCK_RUNTIME_ARN_RE.match(SANDBOX_BEDROCK_RUNTIME_ARN)
        if SANDBOX_BEDROCK_MANAGE_RUNTIME:
            errors.append(
                "SANDBOX_BEDROCK_RUNTIME_ARN names an operator-managed runtime; it requires "
                "SANDBOX_BEDROCK_MANAGE_RUNTIME=false"
            )
        if match is None:
            errors.append(
                "SANDBOX_BEDROCK_RUNTIME_ARN must be an AgentCore runtime ARN "
                "(arn:aws:bedrock-agentcore:<region>:<account>:runtime/<id>)"
            )
        elif SANDBOX_BEDROCK_REGION and match["region"] != SANDBOX_BEDROCK_REGION:
            errors.append(
                f"SANDBOX_BEDROCK_RUNTIME_ARN is in {match['region']}, but SANDBOX_BEDROCK_REGION is "
                f"{SANDBOX_BEDROCK_REGION}"
            )
    if SANDBOX_BEDROCK_MANAGE_RUNTIME:
        if not SANDBOX_BEDROCK_IMAGE:
            errors.append("SANDBOX_PROVIDER=bedrock requires SANDBOX_BEDROCK_IMAGE")
        if not SANDBOX_BEDROCK_ROLE_ARN:
            errors.append("SANDBOX_PROVIDER=bedrock requires SANDBOX_BEDROCK_ROLE_ARN")
        if bool(SANDBOX_BEDROCK_SUBNETS) != bool(SANDBOX_BEDROCK_SECURITY_GROUPS):
            errors.append("SANDBOX_BEDROCK_SUBNETS and SANDBOX_BEDROCK_SECURITY_GROUPS must be set together")
        elif not SANDBOX_BEDROCK_SUBNETS and not SANDBOX_ALLOW_INTERNET:
            errors.append(
                "SANDBOX_PROVIDER=bedrock without SANDBOX_BEDROCK_SUBNETS runs sandboxes in PUBLIC network mode, "
                "with internet access; set SANDBOX_BEDROCK_SUBNETS and SANDBOX_BEDROCK_SECURITY_GROUPS, or set "
                "SANDBOX_ALLOW_INTERNET=true to accept that"
            )
        if not 60 <= SANDBOX_BEDROCK_MAX_LIFETIME_SECONDS <= 28_800:
            errors.append("SANDBOX_BEDROCK_MAX_LIFETIME_SECONDS must be between 60 and 28800")
        if not 60 <= SANDBOX_SESSION_TIMEOUT_SECONDS <= SANDBOX_BEDROCK_MAX_LIFETIME_SECONDS:
            errors.append(
                "SANDBOX_SESSION_TIMEOUT_SECONDS is the Bedrock runtime's idle timeout and must be between 60 "
                "and SANDBOX_BEDROCK_MAX_LIFETIME_SECONDS"
            )
    return errors


def sandbox_agent_bedrock_configuration_errors() -> list[str]:
    """Every reason the coding agent's Bedrock runtime settings cannot work, or ``[]``.

    Not a startup check: the coding agent is enabled by configuration (WF-007),
    so these are reported when a run is refused, and logged by the Temporal
    worker, rather than stopping a process that may never run one.
    """
    errors: list[str] = []
    if SANDBOX_AGENT_BEDROCK_RUNTIME_ARN:
        match = _SANDBOX_BEDROCK_RUNTIME_ARN_RE.match(SANDBOX_AGENT_BEDROCK_RUNTIME_ARN)
        if SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME:
            errors.append(
                "SANDBOX_AGENT_BEDROCK_RUNTIME_ARN names an operator-managed runtime; it requires "
                "SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME=false"
            )
        if match is None:
            errors.append(
                "SANDBOX_AGENT_BEDROCK_RUNTIME_ARN must be an AgentCore runtime ARN "
                "(arn:aws:bedrock-agentcore:<region>:<account>:runtime/<id>)"
            )
        elif SANDBOX_BEDROCK_REGION and match["region"] != SANDBOX_BEDROCK_REGION:
            errors.append(
                f"SANDBOX_AGENT_BEDROCK_RUNTIME_ARN is in {match['region']}, but SANDBOX_BEDROCK_REGION is "
                f"{SANDBOX_BEDROCK_REGION}"
            )
        if SANDBOX_AGENT_BEDROCK_RUNTIME_ARN == SANDBOX_BEDROCK_RUNTIME_ARN:
            errors.append("the coding agent cannot share the chat sandbox's runtime (SANDBOX_BEDROCK_RUNTIME_ARN)")
    if SANDBOX_AGENT_BEDROCK_RUNTIME_NAME and SANDBOX_AGENT_BEDROCK_RUNTIME_NAME == SANDBOX_BEDROCK_RUNTIME_NAME:
        errors.append("the coding agent cannot share the chat sandbox's runtime (SANDBOX_BEDROCK_RUNTIME_NAME)")
    if SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME:
        if not SANDBOX_AGENT_BEDROCK_IMAGE:
            errors.append("the coding agent on bedrock requires SANDBOX_AGENT_BEDROCK_IMAGE")
        if not SANDBOX_AGENT_BEDROCK_ROLE_ARN:
            errors.append("the coding agent on bedrock requires SANDBOX_AGENT_BEDROCK_ROLE_ARN")
        if bool(SANDBOX_AGENT_BEDROCK_SUBNETS) != bool(SANDBOX_AGENT_BEDROCK_SECURITY_GROUPS):
            errors.append(
                "SANDBOX_AGENT_BEDROCK_SUBNETS and SANDBOX_AGENT_BEDROCK_SECURITY_GROUPS must be set together"
            )
    return errors


# Coding-agent settings that no longer exist, and what replaced each. Reported
# when a run is refused, rather than ignored: each one's old meaning (an empty
# value picking E2B's own template, a run-time install from a lock) is gone.
_REMOVED_SANDBOX_AGENT_SETTINGS = {
    "SANDBOX_AGENT_TEMPLATE": "set SANDBOX_AGENT_E2B_TEMPLATE instead",
    "SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE": "set SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE instead",
    "SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS_FILE": (
        "the proxy's requirements are built into its template (SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE)"
    ),
}


def removed_sandbox_agent_settings() -> list[str]:
    """One message per removed coding-agent setting that is still set, or ``[]``."""
    return [
        f"{name} is no longer supported: {replacement}"
        for name, replacement in _REMOVED_SANDBOX_AGENT_SETTINGS.items()
        if os.environ.get(name, "").strip()
    ]


def validate_sandbox_settings() -> None:
    """Refuse to start with a sandbox configuration that cannot work."""
    errors = sandbox_configuration_errors()
    if errors:
        raise RuntimeError("Invalid sandbox configuration: " + "; ".join(errors))


# OAuth 2.0 Authorization Server Metadata (RFC 8414) for MCP clients.
# When set, Seizu exposes /.well-known/oauth-authorization-server so MCP clients
# (e.g. Claude Desktop) can discover the OAuth flow and authenticate users
# without requiring a pre-issued token.
# Set these to the authorization and token endpoints of your OIDC provider.
# Example (Authentik): https://authentik.example.com/application/o/seizu/authorize/
# Leave empty to disable the metadata endpoint.
MCP_OAUTH_ISSUER = str_env("MCP_OAUTH_ISSUER", "")
MCP_OAUTH_AUTHORIZATION_ENDPOINT = str_env("MCP_OAUTH_AUTHORIZATION_ENDPOINT", "")
MCP_OAUTH_TOKEN_ENDPOINT = str_env("MCP_OAUTH_TOKEN_ENDPOINT", "")
# Public base URL of the MCP endpoint (e.g. https://seizu.example.com/api/v1/mcp).
# Required for OAuth discovery: used in the WWW-Authenticate resource_metadata
# header and the RFC 9728 protected resource metadata document.
# Leave empty to disable protected-resource metadata.
MCP_RESOURCE_URL = str_env("MCP_RESOURCE_URL", "")
# Override the RFC 7591 dynamic client registration endpoint advertised in the
# OAuth metadata. When unset and both MCP_RESOURCE_URL and OIDC_CLIENT_ID are
# configured, Seizu serves its own lightweight DCR endpoint that returns the
# pre-configured OIDC_CLIENT_ID so MCP clients don't need a DCR-capable IdP.
MCP_OAUTH_REGISTRATION_ENDPOINT = str_env("MCP_OAUTH_REGISTRATION_ENDPOINT", "")
