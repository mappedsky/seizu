# Security Guidance

Seizu exposes operational views over a security graph held in Neo4j or ArcadeDB. Treat access to Seizu as access to the graph data itself, and treat access to the Query Console, MCP `graph__query`, and Cypher-backed toolsets as high-trust capabilities.

This page covers the recommended production posture for Seizu and the hardening settings for the graph database underneath it, with a section for each engine, Neo4j and ArcadeDB.

## Production checklist

- Require authentication for every Seizu request.
- Validate JWT issuer and audience, and use a strong signing algorithm allowlist.
- Assign the least-privileged Seizu role that supports each user's workflow.
- Keep ad-hoc Cypher execution limited to trusted roles that explicitly need `query:execute`.
- Prefer report views for read-only consumers; report queries are signed by the backend and are the safer default for shared dashboards.
- Limit MCP built-ins to the groups users actually need.
- Give Seizu's queries a read-only graph database user, and every other service its own user.
- Keep the graph database reachable only from Seizu, workers, and trusted sync jobs.
- Disable the graph database's `LOAD CSV` network and local-file access unless you explicitly need it.
- Keep the procedures Cypher can call to a minimal allowlist: Neo4j's extension allowlist, and on both engines Seizu's `QUERY_VALIDATOR_ALLOWED_PROCEDURES`, naming procedures rather than prefixes.
- Run Seizu and the graph database behind TLS at the network edge.
- Keep Seizu, the graph database, APOC, and base container images patched.
- Protect graph data, report-store data, logs, backups, and config files with the same care as production credentials.
- Consider [AWS KMS](kms.md) for session and token-vault encryption, so no long-lived encryption key lives in configuration.

## Seizu authentication

Do not run production with authentication disabled.

Set:

```bash
DEVELOPMENT_ONLY_REQUIRE_AUTH=true
JWKS_URL=https://idp.example.com/application/o/seizu/jwks/
JWT_ISSUER=https://idp.example.com/application/o/seizu/
JWT_AUDIENCE=seizu
ALLOWED_JWT_ALGORITHMS=RS256,ES256,ES512
OIDC_AUTHORITY=https://idp.example.com/application/o/seizu/
OIDC_CLIENT_ID=seizu
OIDC_SCOPE="openid email"
```

Use `JWT_ISSUER` and `JWT_AUDIENCE` whenever your identity provider can issue stable values. Leaving them empty makes token validation less specific than it should be in production.

### Split internal and external OIDC hostnames

`OIDC_INTERNAL_AUTHORITY` exists for deployments where the backend cannot reach
the public `OIDC_AUTHORITY` hostname: browsers are sent to the external
authority, while the server fetches discovery and exchanges codes against the
internal one.

**Both hostnames must present the same `issuer`.** Seizu's durable identity is
`(iss, sub)`, so an identity provider that derives its issuer from the request
host — Authentik does — hands the same person two user records, one per
authentication path:

```
external (idp.example.com)  -> https://idp.example.com/application/o/seizu/     <- browser, MCP and CLI clients
internal (idp.internal)     -> https://idp.internal/application/o/seizu/        <- backend BFF code exchange
```

Nothing downstream can tell those identities apart, so everything owner-scoped
diverges silently: private reports, query history, chat sessions and threads,
scheduled chats, and action confirmations. In particular an MCP-initiated
confirmation cannot be approved from the browser UI, because the browser is a
different `user_id` than the MCP client.

Pinning `JWT_ISSUER` does not fix this: it pins exactly one value, so the other
authentication path then fails validation outright. With two issuers in play
there is no correct single setting, so the fix belongs at the identity provider
or in the network. Two shapes work.

**One hostname, two network paths — split-horizon DNS.** `idp.example.com`
resolves to a private address inside your network and a public one outside.
Every party uses the same URL, so a host-derived issuer is single-valued by
construction, the certificate matches the name everyone dials, and
`OIDC_INTERNAL_AUTHORITY` is not needed at all — leave it unset and point
`OIDC_AUTHORITY`, `JWKS_URL` and `JWT_ISSUER` at the one name. Where DNS cannot
be split, an internal reverse proxy holding the same name and certificate is
the equivalent. This is the shape to prefer, and the one Seizu's own dev stack
uses (via a loopback forwarder rather than a resolver).

**Two hostnames, with a provider that pins its issuer.** Some providers publish
a fixed issuer independent of the request host while still adapting the
backchannel endpoints to whoever asked. Keycloak is the reference case:

```bash
kc.sh start --hostname https://idp.example.com --hostname-backchannel-dynamic true
```

The `iss` claim and the browser-facing URLs stay `https://idp.example.com`,
while a discovery document fetched from inside your network comes back with
reachable internal token, introspection and JWKS endpoints. Seizu supports this
directly: set `OIDC_INTERNAL_AUTHORITY` to the internal hostname, and the
externally-advertised issuer on an internally-fetched document validates
cleanly. Both authentication paths then carry the same `iss`, and `JWT_ISSUER`
can be pinned to it.

**What does not work is a host-derived issuer reached under two hostnames.**
Authentik is the common example — its issuer comes from
`request.build_absolute_uri()`, and its "issuer mode" setting only chooses the
URL path, not the host — so no provider-side configuration resolves it and one
of the two shapes above is required. Forcing a canonical `Host` /
`X-Forwarded-Host` from a trusted proxy does make the provider stamp one
issuer, but it then advertises the external endpoints to your internal caller,
so you need those reachable anyway and have arrived back at split-horizon DNS.

Seizu compares the two discovery documents at startup when
`OIDC_INTERNAL_AUTHORITY` is set and differs from `OIDC_AUTHORITY`, and logs a
mismatch at `ERROR`. Set `OIDC_REQUIRE_CONSISTENT_ISSUER=true` to make it a
startup failure instead. The check is best-effort: when the backend cannot
reach the external authority at all it logs a warning that consistency could
not be verified.

Already-forked accounts are not merged automatically. Once the provider emits a
single issuer, the records created under the retired one keep whatever was
filed against them — private reports, query history, chat threads, scheduled
chats — and simply stop being reachable by their owner. Re-create anything
worth keeping under the surviving identity.

If Seizu is exposed through HTTPS directly, keep `TALISMAN_FORCE_HTTPS=true`. If TLS terminates at a load balancer or ingress, enforce HTTPS and HSTS there and set Seizu's proxy headers correctly for your deployment.

## RBAC

Seizu resolves a role from the configured JWT claim and maps it to permissions.

Use built-in roles conservatively:

| Role | Use |
|------|-----|
| `seizu-viewer` | Read reports and dashboard. No ad-hoc query console or query history access. |
| `seizu-editor` | Viewer plus report authoring, chat tool/skill use (`chat:tools:call`, `chat:skills:call`), chat confirmation bypass (`chat:bypass_permissions`), and scheduled chats (`chat:schedule`). |
| `seizu-admin` | Editor plus toolsets, tools, plugins, workflows, roles, graph sync (`graph_sync:*`), and administrative objects. |

Recommended settings:

```bash
RBAC_ROLE_CLAIM=seizu_role
RBAC_DEFAULT_ROLE=
```

Setting `RBAC_DEFAULT_ROLE=` denies access when the token does not contain an explicit Seizu role. This is safer than silently assigning a default role to every authenticated user.

Use user-defined roles for narrower access. For example, separate report authors from users who can manage workflows or toolsets.
If a user truly needs ad-hoc Cypher, grant `query:execute` only to a tightly scoped role and keep that role out of general viewer assignments.

### Headless role snapshots

Scheduled chats and Temporal AI activities execute without a live bearer
token. They resolve permissions from the role claim stored on the user's last
authenticated Seizu request. Identity-provider role changes are therefore not
background-synchronized, and the propagation lag is unbounded until that user
authenticates again. A downgraded user may retain
`chat:bypass_permissions` for headless runs during that interval.

For immediate revocation, archive the Seizu user or disable their schedules
and workflows. Treat bypass audit logs as a detection control, not as
revocation enforcement.

## Report Query Signing Secret

`REPORT_QUERY_SIGNING_SECRET` signs the backend-issued capability tokens used by report panels.
Treat it like any other application signing key:

- Use a cryptographically random secret.
- Use at least 32 bytes of entropy; 64 bytes is a better default.
- Encode it as hex or base64, then store the encoded string in your secret manager or deployment env vars.
- If you use hex, 32 bytes becomes 64 characters and 64 bytes becomes 128 characters.
- If you use base64, 32 bytes is typically 44 characters with padding; longer secrets will be proportionally longer.
- Generate a fresh value per deployment environment. Do not reuse the same secret across dev, staging, and production unless you have a deliberate reason to do so.
- Keep it stable across restarts so existing report tokens remain valid until they expire.
- Rotate it if the secret is exposed; rotation invalidates outstanding report tokens immediately.

Example generation commands:

```bash
openssl rand -hex 32
openssl rand -base64 48
python - <<'PY'
import secrets
print(secrets.token_hex(32))
PY
```

Prefer a longer secret if your secret storage format allows it. The exact encoding does not matter as long as the full random value is preserved without truncation or normalization.

## Query Execution

Seizu validates Cypher before execution:

- The graph database's `EXPLAIN` must classify the query as read-only.
- `LOAD CSV`, `USE`, administration commands, APOC's dynamic Cypher functions, and every procedure not on the engine's allowlist are blocked.
- The validator scans original, comment-stripped, and Cypher Unicode-decoded forms to catch common obfuscation.
- Queries run in sessions opened in read access mode. That mode tells the driver where to route them; it is not access control, and a write sent in it is not guaranteed to be refused.

This validation is the application's control, not the only one. The database's own permissions are the boundary that holds if a query gets past the validator, so give Seizu's queries a read-only database user (see the section for your engine below). Query-capable users can still read data they are allowed to query. Do not give Query Console or MCP graph-query permissions to users who should not have broad graph read access. Datasets enabled for [graph sync](graph-sync.md) are part of what those users can read.
With the current split between execution paths:

- `POST /api/v1/query/adhoc` is for trusted ad-hoc exploration and always records query history.
- `POST /api/v1/query/report` is for report panels and only accepts backend-signed tokens bound to the current user and report version.
- Report tokens are short-lived capabilities. Treat them as authorization artifacts, not as values to expose or store outside the request flow.
- Report API responses do not include `query_capabilities` unless the caller explicitly opts in with `include_query_capabilities=true`.

When writing reports, workflows, and tools:

- Prefer parameters for user-controlled values.
- Do not concatenate untrusted values into Cypher.
- Avoid dynamic labels, relationship types, and property names unless the value comes from a strict allowlist.
- Add explicit `LIMIT` values to exploratory queries.
- Keep returned columns narrow; avoid returning entire nodes if a few fields are enough.
- Treat error messages, query history, and signed report-query tokens as sensitive.
- Keep report panels on signed report execution; do not route them through the ad-hoc console path.

## MCP

The MCP endpoint can expose Seizu management tools and user-defined Cypher-backed tools to LLM clients.

Recommended settings:

```bash
MCP_ENABLED=true
MCP_ENABLED_BUILTINS=graph,reports
```

Only enable the built-in groups that users actually need. Use `MCP_ENABLED_BUILTINS=none` if you only want user-defined toolsets exposed.

For MCP clients that support OAuth discovery, configure:

```bash
MCP_OAUTH_AUTHORIZATION_ENDPOINT=https://idp.example.com/application/o/seizu/authorize/
MCP_OAUTH_TOKEN_ENDPOINT=https://idp.example.com/application/o/token/
MCP_OAUTH_ISSUER=https://idp.example.com/application/o/seizu/
MCP_RESOURCE_URL=https://seizu.example.com/api/v1/mcp
```

Toolsets should be treated like code:

- Review Cypher before enabling a tool.
- Keep parameters typed and required where possible.
- Return the minimum useful data.
- Disable or delete tools that are no longer used.
- Use version history to audit changes.

## Workflows

Workflows run without an interactive user at execution time, so nobody is there
to approve anything they do. Keep them narrowly scoped.

Recommendations:

- Require `workflows:write` only for trusted administrators. `scheduled_queries:write`
  remains an alias for one release; grant neither more widely than the other.
- Review destination activity configs, especially Slack channels and SQS queue names.
- Avoid placing secrets in activity configuration.
- Keep result sizes bounded.
- Disable workflows that are no longer required.
- Run the Temporal worker with only the cloud permissions its configured activities need.
- Treat workflows that run an AI session (`agent_chat`) as the widest case: they
  execute as their creator with that user's permissions and no interactive
  confirmation. See [headless runs](chat.html#tool-access-and-action-confirmations).

## Report Store And Secrets

Reports, workflows, roles, toolsets, tools, and plugins are stored in the report store. Protect that store as configuration state, not as disposable cache.

Recommendations:

- Limit PostgreSQL credentials to the minimum required databases and schemas.
- Encrypt storage volumes and managed database storage.
- Back up report-store data and test restore paths.
- Keep Slack tokens, OIDC client secrets, database passwords, and cloud credentials in a secret manager.
- Do not commit `.env`, credentials files, or generated local state.

## Graph database network exposure

The graph database should not be directly reachable from end users, whichever engine you run.

Recommended production topology:

- Browser/users -> Seizu frontend/API only.
- Seizu API/workers -> graph database Bolt.
- Cartography/sync jobs -> graph database Bolt.
- No public listener for the graph database's HTTP, HTTPS, or Bolt ports.

The default development compose stack does not publish graph database ports to the host. Keep that pattern in production unless you have a specific operational need.

If direct administration is required, use a private network, VPN, bastion host, or short-lived port forward. Where your environment allows it, also restrict outbound traffic from the database host, including DNS lookups through resolvers outside your network.

## TLS

Use TLS at the public edge for Seizu. For the graph database, also consider TLS for Bolt traffic, especially when Seizu and the database are not on the same trusted private network; each engine's section below names its setting. Enabling it requires certificate configuration and the corresponding Seizu driver URI and settings. Do not enable it without testing the Seizu backend, workers, CLI, and sync jobs against the TLS-enabled endpoint.

## Neo4j

### Authentication and roles

The development compose stack uses `NEO4J_AUTH=none` for convenience. Do not use that in production.

Production should enable Neo4j authentication and use a dedicated Seizu database user:

```bash
NEO4J_AUTH=neo4j/<strong-password>
NEO4J_USER=seizu
NEO4J_PASSWORD=<strong-password>
```

With Neo4j Enterprise, give Seizu's user the built-in `reader` role, or a role with no more than read access to the graph, and give graph sync its own user with the role in [graph sync](graph-sync.md). Keep operational administrator accounts separate from application accounts.

Neo4j Community has no roles, so every user can write. There, Seizu's validator is the only control against writes (the read access mode of its sessions is a routing hint, not a guarantee): keep `query:execute` and MCP graph queries to trusted users.

### LOAD CSV and SSRF

Seizu does not need arbitrary Cypher-originated HTTP, FTP, or local-file imports for normal operation. Harden Neo4j so a future validator bypass still cannot make outbound requests or read local files.

Recommended Neo4j 5.x settings:

```properties
dbms.security.allow_csv_import_from_file_urls=false
internal.dbms.cypher_ip_blocklist=0.0.0.0/0,::/0
```

In Docker environment-variable form:

```bash
NEO4J_dbms_security_allow__csv__import__from__file__urls=false
NEO4J_internal_dbms_cypher__ip__blocklist=0.0.0.0/0,::/0
```

`dbms.security.allow_csv_import_from_file_urls=false` disables `file:///` reads through `LOAD CSV`.

`internal.dbms.cypher_ip_blocklist=0.0.0.0/0,::/0` blocks all IPv4 and IPv6 HTTP/FTP requests made by Cypher features such as `LOAD CSV`.

If your Neo4j deployment has a legitimate import workflow, prefer offline `neo4j-admin database import` or a tightly controlled import directory. If you must allow network loading, block metadata and internal ranges at both Neo4j and network egress layers.

Limiting where `LOAD CSV` may connect does not stop it from sending data out. An address blocklist or an egress firewall can only judge a host name once it has been resolved, so the lookup itself still happens, and a query can build that name from graph data (`<encoded data>.attacker.example`). Whenever `LOAD CSV` keeps any network access, also restrict DNS from the database host: let it resolve only the names it needs, through a resolver that does not forward other names to the internet.

### APOC and extensions

APOC and other Neo4j extensions increase the callable surface from Cypher. Load only what you need.

Seizu's development compose stack uses a narrow APOC utility allowlist:

```properties
dbms.security.procedures.allowlist=apoc.convert.*,apoc.text.*
dbms.security.procedures.unrestricted=apoc.convert.*,apoc.text.*
```

In Docker environment-variable form:

```bash
NEO4J_dbms_security_procedures_allowlist=apoc.convert.*,apoc.text.*
NEO4J_dbms_security_procedures_unrestricted=apoc.convert.*,apoc.text.*
```

Avoid broad settings such as:

```properties
dbms.security.procedures.allowlist=*
dbms.security.procedures.unrestricted=apoc.*
```

Do not install APOC Extended, GDS, custom procedures, or other plugins unless a specific Seizu workflow requires them. If you add a plugin, review:

- Network-capable procedures.
- File import/export procedures.
- Procedures that execute dynamic Cypher.
- Procedures that run writes, background jobs, triggers, or schema operations.

Then update the allowlist and Seizu query validator tests accordingly. In Seizu's own `QUERY_VALIDATOR_ALLOWED_PROCEDURES`, name procedures one by one: an entry ending in a dot allows every procedure under that prefix, and `apoc.` includes APOC's file and network procedures.

### HTTP, Browser, and CORS

If users do not need Neo4j Browser in production, disable Neo4j HTTP/HTTPS listeners or keep them on a private administrative network.

Relevant settings include:

```properties
server.http.enabled=false
server.https.enabled=false
dbms.security.http_access_control_allow_origin=https://seizu.example.com
```

Only keep HTTP enabled when you need health checks, Browser, or administrative access. If it is enabled, do not expose it publicly.

### TLS

Neo4j Bolt TLS is controlled by:

```properties
server.bolt.tls_level=REQUIRED
```

### References

These upstream Neo4j pages are useful when hardening an environment:

- [Neo4j security checklist](https://neo4j.com/docs/operations-manual/current/security/checklist/)
- [Securing Neo4j extensions](https://neo4j.com/docs/operations-manual/current/security/securing-extensions/)
- [APOC security guidelines](https://neo4j.com/docs/apoc/current/security-guidelines/)
- [Protecting Neo4j against SSRF](https://neo4j.com/developer/kb/protecting-against-ssrf/)
- [Protecting against Cypher injection](https://neo4j.com/developer/kb/protecting-against-cypher-injection/)

## ArcadeDB

ArcadeDB enforces per-type permissions in its open-source server, so a read-only user for Seizu's queries is a strong control: it holds even if a query gets past Seizu's validator. Most of what else needs hardening comes from defaults suited to a standalone database server rather than one behind an application. The dev stack (`make arcadedb`) applies the settings below, except production mode, TLS, the Bolt interface and the heap dump directory: it runs in `test` mode, with `arcadedb.txWalFlush=1`, so that developers see ArcadeDB's error messages. See [graph engines](graph-engines.md) for how Seizu works with ArcadeDB.

ArcadeDB settings are Java system properties: in the Docker image, pass them as `-D` options in `ARCADEDB_SETTINGS`, for example `-Darcadedb.opencypher.loadCsv.allowRemoteUrls=false`.

### Users and permissions

Give each service its own user, and keep the root user for administration:

- **Seizu's queries** (`NEO4J_USER`): a group whose only access is `readRecord` on every type (`"*"`).
- **Graph sync** (`GRAPH_SYNC_NEO4J_USER`): the group described in the ArcadeDB part of [graph sync](graph-sync.md).
- **Cartography**: create, read, update and delete on every type, and `updateSchema`.

As Seizu's query user, ArcadeDB refuses writes in any form (including through procedures and `CALL { } IN TRANSACTIONS`), schema changes, user administration, `EXPORT`, `BACKUP` and `IMPORT DATABASE`, JavaScript, and access to other databases on the same server.

Declare users in `server-users.jsonl` with hashed passwords. Don't create them with Cypher `CREATE USER`, which gives a new user admin rights on every database, and don't set the root password with `-Darcadedb.server.rootPassword`, which puts it in the process arguments.

### What a reader can see

Read access is granted per type and covers every property of every record of that type; ArcadeDB has no property-level read rule. Anything stored in the graph is readable by every Seizu user who may run queries. A user can also list the databases it may access, which includes the server's address.

### LOAD CSV, SSRF and DNS

By default, `LOAD CSV` from a `file:` URL needs the `updateSecurity` permission, but `http://` and `https://` URLs are open to every user. Loopback, private and link-local addresses are refused, but only after the host name has been resolved. A query can therefore still make the server look up a name built from graph data, which carries that data out through DNS, and the refusal message names the address the name resolved to.

Turn both off:

```properties
arcadedb.opencypher.loadCsv.allowFileUrls=false
arcadedb.opencypher.loadCsv.allowRemoteUrls=false
```

With remote URLs off, ArcadeDB refuses a remote `LOAD CSV` before resolving anything.

If you need remote `LOAD CSV`, limiting where it may connect, by ArcadeDB's address checks (`arcadedb.opencypher.loadCsv.blockedIpRanges`) or by an egress firewall, does not stop it from sending data out: the name is still resolved, and a query can build it from graph data (`<encoded data>.attacker.example`). Also restrict DNS from the database host: let it resolve only the names it needs, through a resolver that does not forward other names to the internet.

### Procedures and functions

ArcadeDB includes procedures and functions modelled on APOC, under their own names and under `apoc.`, and they cannot be turned off: ArcadeDB has no setting that removes a procedure and no permission to call one. Procedures that write are still held to the user's permissions, but `do.when` runs a query passed to it as a string, and `algo.*` runs graph algorithms over the whole graph.

Seizu's procedure allowlist is therefore the only control over which procedures Seizu's users can call. Keep `QUERY_VALIDATOR_ALLOWED_PROCEDURES` to named procedures, and never allow the `apoc.` prefix, which on ArcadeDB includes `apoc.do.when`, the write procedures and the graph algorithms.

### HTTP server, Studio and other protocols

ArcadeDB's HTTP server always starts, on every interface by default, carrying Studio, the HTTP API and an MCP plugin that loads automatically. Database users work there as well as over Bolt, and over HTTP they can also run SQL, Gremlin and SQL scripts. Permissions are the same in every language, but any user can write lines to the server log with SQL `CONSOLE.log`.

```properties
arcadedb.server.plugins=Bolt:com.arcadedb.bolt.BoltProtocolPlugin
arcadedb.server.httpIncomingHost=127.0.0.1
arcadedb.polyglotEngineEnabled=false
```

- Load only the Bolt plugin, so the Postgres, Redis, MongoDB, gRPC and Gremlin listeners stay off.
- Bind the HTTP server to loopback, or keep its ports off every network Seizu's users can reach. Loopback still serves a container health check.
- Disable the MCP plugin in `config/mcp-config.json`.
- Turn off the polyglot (JavaScript) engine.
- Bind Bolt (`arcadedb.bolt.host`, `0.0.0.0` by default) to the interface Seizu reaches it on, if the host has others.

### Server mode and error messages

Run the server in `production` mode:

```properties
arcadedb.server.mode=production
```

ArcadeDB, including its Docker image, starts in `development` mode by default. `development` and `test` mode:

- send clients ArcadeDB's full error messages, which can include file paths, URLs, addresses and other internal details. Seizu shows them to the user who ran the query, and the chat agent sends them to its model provider.
- leave `arcadedb.txWalFlush` at `0`, so transactions committed just before an operating system crash or power loss can be lost. Production mode sets it to `1`.
- always serve Studio from the HTTP server. Production mode serves it only with `arcadedb.studio.enabled=true`.
- leave `LOAD CSV` from files on unless `arcadedb.opencypher.loadCsv.allowFileUrls=false` is set.

In production mode ArcadeDB sends clients only the error's status code, with "The request failed. Check the server log for the details" in place of the message. Seizu therefore tells users less about a failed query than it does on Neo4j: the kind of error the code names, and hints read from the query such as an unknown label or function, but not ArcadeDB's own explanation. Query generation's repair step and the chat agent have only the same to correct a query from. [Graph engines](graph-engines.md#error-messages-in-arcadedbs-production-mode) describes what Seizu reports. The full messages are in ArcadeDB's server log.

If you choose `test` mode for its error messages, set `arcadedb.txWalFlush=1`, keep Studio unreachable as described above, and treat error messages as sensitive, as described under Query Execution above.

### TLS

ArcadeDB Bolt TLS uses the shared `arcadedb.ssl.*` key and trust store settings:

```properties
arcadedb.bolt.ssl=REQUIRED
```

Avoid `OPTIONAL`, which accepts plaintext on the same port: a client that falls back to plaintext sends its credentials in the clear.

### Logs, backups and heap dumps

ArcadeDB's startup script writes a heap dump to the log directory when the JVM runs out of memory. The dump holds whatever was in memory, including graph data, and the log directory is a volume in the Docker image, so the dump outlives the container. Protect the log and backup volumes as you protect the database volume, or set `ARCADEDB_HEAP_DUMP_DIR` to an empty value to turn heap dumps off.

## Logging And Audit

Recommendations:

- Keep Seizu API logs and graph database logs available for investigation.
- Avoid DEBUG logging in production unless actively investigating an issue.
- Treat query text as sensitive because it can include labels, properties, internal identifiers, and user-entered values.
- Review query history retention expectations with your users.
- Monitor for blocked validation attempts, repeated query errors, and unusually large result sets.
