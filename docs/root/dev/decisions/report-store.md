# Report store decisions (`STO`)

Decisions about how reports, versions and related entities are persisted, and
how stored secrets are encrypted. For database configuration see the
[backend install docs](../../install/backend.md); for breaking migrations see
the [upgrade guide](../../install/upgrading.md); for KMS see
[KMS](../../install/kms.md).

Primary code: `reporting/services/report_store/`,
`reporting/services/token_vault.py`, `reporting/services/encryption.py`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [STO-001](#sto-001) | The persistence backend is selected behind `get_store()` — superseded by STO-005 |
| [STO-002](#sto-002) | DynamoDB report-list records duplicate report metadata — superseded by STO-005 |
| [STO-003](#sto-003) | The DynamoDB spaces index is optional — superseded by STO-005 |
| [STO-004](#sto-004) | Alembic is the sole startup schema owner |
| [STO-005](#sto-005) | PostgreSQL is the only application and checkpoint store |
| [STO-006](#sto-006) | Plugin packages are immutable revisions over content-addressed blobs |
| [STO-007](#sto-007) | Plugin seeds reference packages beside the YAML configuration |
| [STO-008](#sto-008) | Legacy skillset projection is single-writer at startup |
| [STO-009](#sto-009) | Production skillsets cut over through an explicit same-ID package |
| [STO-010](#sto-010) | Plugin edits are staged in the client and published as one package |
| [STO-011](#sto-011) | Model profiles are versioned records with one enabled default |
| [STO-012](#sto-012) | Application identifiers are UUIDv7 strings |
| [STO-013](#sto-013) | Gateway connection records are observations, not credentials |
| [STO-014](#sto-014) | Elicitation groups are claimed together and bounded per owner thread |
| [STO-015](#sto-015) | Delegated grants are encrypted with their own key, behind a swappable cipher |
| [STO-016](#sto-016) | Seizu's dynamic client registrations are stored encrypted, one per issuer and redirect URI |
| [STO-017](#sto-017) | KMS seals each value under its own data key, with a context that names only purpose and deployment |
<!-- /decision-index -->

<a id="sto-001"></a>

## STO-001 — The persistence backend is selected behind `get_store()` — superseded by STO-005

Seizu exposed DynamoDB and SQL implementations through one backend-neutral
report-store facade.

<a id="sto-002"></a>

## STO-002 — DynamoDB report-list records duplicate report metadata — superseded by STO-005

DynamoDB list queries read a full metadata duplicate rather than the report's
canonical metadata item.

<a id="sto-003"></a>

## STO-003 — The DynamoDB spaces index is optional — superseded by STO-005

Space report listing used an optional sparse GSI with a full-partition fallback.

<a id="sto-004"></a>

## STO-004 — Alembic is the sole startup schema owner

**Applies to:** `report_store/migrations.py`, `reporting/migrations/versions/`

`SQLModelReportStore.initialize()` upgrades to head under a pg advisory lock so
concurrent workers don't race.

**Every operation must be inspector-guarded.** The baseline `0001` runs
`SQLModel.metadata.create_all` on a fresh database, so every later revision may
find what it adds already present. Verify against a fresh volume and an upgraded
database; `0005_spaces.py` is the template. Unit tests inject SQLite engines
(runtime accepts only PostgreSQL), and guarded revisions keep those fast tests
exercising both starting shapes.

<a id="sto-005"></a>

## STO-005 — PostgreSQL is the only application and checkpoint store

**Applies to:** `report_store/__init__.py`, `report_store/sql.py`,
`chat_graph.initialize_chat_checkpoints`, Compose, and persistence settings

The facade stays stable for callers but constructs `SQLModelReportStore`
directly; checkpoints always use `AsyncPostgresSaver`. The application and
checkpoint databases are configured independently, since their retention,
migrations, permissions and backups differ. LangGraph owns its checkpoint schema
behind an advisory lock.

**Startup rejects every removed backend selector and DynamoDB setting.**
Ignoring one could let an upgraded deployment serve traffic against an empty
PostgreSQL database — data loss disguised as a successful rollout. The upgrade
guide's "Migrating from DynamoDB to PostgreSQL" covers the procedure; legacy
checkpoint history is disposable and not copied.

<a id="sto-006"></a>

## STO-006 — Plugin packages are immutable revisions over content-addressed blobs

**Applies to:** `PluginRecord`, `PluginVersionRecord`, `PluginBlobRecord`,
`PluginFileRecord`

Manifests, indexed skills, file manifests and SHA-256-addressed file bytes are
stored; a publish creates one immutable revision atomically. Blobs are shared
across revisions and plugins, so `delete_plugin` collects the ones it orphaned
rather than cascading.

**Why:** files must stay byte-identical for resource reads and sandbox execution
during a turn, and most files repeat between versions. Mutable paths would make
a revision URI lie; copying every file per revision pays the full package for a
metadata change.

<a id="sto-007"></a>

## STO-007 — Plugin seeds reference packages beside the YAML configuration

**Applies to:** `ReportingConfig.plugins`, `seed._seed_plugins`

A plugin seed names a directory or ZIP relative to the YAML file, keyed by its
expected plugin id, and installs through the ordinary package API; content
digests make reruns idempotent. Export keeps declared sources and invents none.

**Why:** binaries, scripts and the package hierarchy have no faithful inline
YAML form. A relative source keeps package and configuration relocatable
together, and the expected-id key catches a package in the wrong slot.

<a id="sto-008"></a>

## STO-008 — Legacy skillset projection is single-writer at startup

**Applies to:** `SQLModelReportStore._migrate_legacy_skillsets`

The legacy-skillset-to-plugin projection runs under a transaction advisory
lock; every worker still runs the idempotent check, one at a time.

**Why:** the schema migration lock doesn't cover the data projection after it,
and two fresh workers inserting the same plugin failed worker boot.

<a id="sto-009"></a>

## STO-009 — Production skillsets cut over through an explicit same-ID package

**Applies to:** `ReportingConfig.plugins`, `mcp_runtime.list_prompts_for_user`

A skillset moves off the compatibility projection by seeding a plugin with the
same skillset and skill ids. Plugin prompts take precedence while legacy rows
remain, and legacy writes and deletes touch only packages carrying the
projection marker. The plugin reserves its prompt name before dependency
filtering, so an unavailable plugin skill is absent rather than falling through
to the legacy one; listing and rendering always pick the same source.

**Why:** a differently named package proves mechanics, not equivalence.
Same-id shadowing exercises the real selection path while keeping the legacy
definition as rollback until a package-only seed and an end-to-end turn pass.

<a id="sto-010"></a>

## STO-010 — Plugin edits are staged in the client and published as one package

**Applies to:** `POST /api/v1/plugins/{id}/publish`, `PluginPublishRequest`,
`read_plugin_blob`, `PluginEditor.tsx`

The editor holds every edit in the browser and submits the whole package once.
Unchanged files are sent as their SHA-256 and resolved against that plugin's
blobs; a stale `base_revision` is a `409`.

**Why:** the server-side draft it replaced was saved only on demand (losing
edits to back navigation) and keyed by plugin alone (two authors clobbered each
other). One atomic submit plus one revision comparison replaces a second mutable
copy; digest retention keeps a one-line edit from round-tripping every asset. A
future server-side draft must say which identity owns it and what happens when
the plugin is published elsewhere meanwhile.

**Don't:** resolve a retained digest against any blob in the table — scope it to
the plugin, or a caller could attach content from a package it isn't editing.

<a id="sto-011"></a>

## STO-011 — Model profiles are versioned records with one enabled default

**Applies to:** `model_profiles`, `model_profile_versions`, migrations `0010`
and `0011`, `chat_sessions.model_profile_*`, `scheduled_chats.model_profile_id`

A mutable current record plus immutable versions. A partial unique index allows
at most one default; store mutations keep exactly one enabled default whenever
any profile is enabled (the first is promoted; changing or deleting the default
is refused until another is chosen). Sessions store a nullable profile id,
effort and lock bit, locked in the same transaction as the first turn's
admission; schedules store a nullable profile id. Null follows the current
default (the environment only while no profile is enabled). Run commands carry
the resolved snapshot, not a foreign key.

**Why:** references must survive a disabled or deleted profile so the next run
can demand a replacement, while an admitted run stays reproducible. The index
closes the two-default race; the store adds the exactly-one half an index can't
express. Locking during admission stops a concurrent update moving a captured
turn to another model.

<a id="sto-012"></a>

## STO-012 — Application identifiers are UUIDv7 strings

**Applies to:** `ReportStore.generate_id`, `report_store/sql.py`, `reporting/schema/ids.py`

Server-generated ids are canonical UUIDv7 strings. Existing decimal ids stay
valid (id fields were always strings), so no data is rewritten. Every path,
query or body field carrying a store-minted id validates against
`STORE_ID_PATTERN`, which admits both forms, never a locally written pattern.

**Why:** time-ordered without per-instance machine ids (which Snowflake needed),
and no precision loss when JavaScript treats an id as a number.

<a id="sto-013"></a>

## STO-013 — Gateway connection records are observations, not credentials

**Applies to:** `external_mcp_connections`, migrations `0012`, `0013`

Rows are keyed by user, proxy and a fingerprint of the full non-secret proxy
configuration, holding a bounded status, error code and UTC observation time.
Upserts reject older observations, cached discovery never records a success, and
the API filters to currently enabled per-user proxies. No grant, token or raw
response is stored (grants live in the vault, STO-015). A failed status write is
logged and never replays a call.

**Why:** a headless discovery failure can hide a skill's tools before any error
reaches a transcript, and an in-memory flag would vanish with the worker and be
invisible to the web process. The fingerprint stops a changed endpoint
inheriting the old status.

**Recovery URLs** (`0013`): up to eight validated URLs with opaque elicitation
ids and bounded plain-text explanations, owner-only UI data, never model context
or logs; hidden after an hour and replaced on the next observation, and
revalidated (fingerprint, origin) on read. Backups may retain them, so they must
never themselves authorize linking or carry tokens.

<a id="sto-014"></a>

## STO-014 — Elicitation groups are claimed together and bounded per owner thread

**Applies to:** `chat_elicitations`, migration `0014_chat_elicitations`

Each input request is an owner-scoped row; requests from one MCP result share a
group. Rows hold original arguments, their hash, a proxy snapshot and
continuation state. Responses are decided once by conditional update; execution
locks and consumes the whole answered group, clearing stored responses in the
same transaction. Expiry applies to accepted responses too. Creation locks the
session before counting live requests: 8 per call, 16 per turn, 64 per thread
(consumed rows count until expiry). Session deletion removes rows; a sweep
deletes expired ones in batches.

**Why:** independent claims could replay a continuation with only some answers,
and independent cap checks let parallel workers exceed the bound. Keeping
responses out of public projections stops a reload or replay exposing them to
the model; clearing on claim narrows retention without treating an uncertain
outcome as licence to retry.

<a id="sto-015"></a>

## STO-015 — Delegated grants are encrypted with their own key, behind a swappable cipher

**Applies to:** `delegated_tokens`, migration `0017_delegated_tokens`,
`reporting/services/token_vault.py`, `reporting/services/encryption.py`,
`DELEGATED_TOKEN_ENCRYPTION_KEYS`

One row per user, proxy and protected resource (AGT-059): key id, ciphertext,
revision, refresh claim, timestamps. Listing selects only metadata columns.

- **The whole grant is one ciphertext**, token endpoint and client id included — a clear endpoint lets anyone with database write access redirect the next refresh, refresh token and client secret included.
- **Associated data names the row's owner, proxy and resource**, or a ciphertext copied onto another user's row would decrypt as theirs.
- **Writes are conditional on a random revision.** Rotation makes an unconditional losing write replace a live token with a spent one, and a counter restarts at 1 after disconnect-and-reconnect, letting a stale reader overwrite the new grant.
- **A refresh claim** (`refresh_claimant`, `refresh_claim_expires_at`), taken by conditional update, stops two processes spending one refresh token; conditional writes alone don't (AGT-060). It is a lease, so a crashed holder delays at most one refresh, and not a database lock held across a network call.
- **A row that won't decrypt raises `VaultError` and is kept**: a removed key or damaged row is an operator problem, not silent loss of a connection.

**Not `SESSION_TOKEN_ENCRYPTION_KEY`:** rotating a shared key would disconnect
every gateway (so it would never rotate); the worker needs the vault key but
must not be able to forge sessions; one leak would open browsers' cookies and the
database's grants; and grants live for months, so rows name their key and a
keyring decrypts several at once.

**The cipher is an interface.** `Cipher` is async and each purpose gets one from
a factory in `encryption.py` (`session_cipher`, `delegated_token_cipher`), the
only place a provider is chosen. Cookies keep their headerless
`nonce || ciphertext` format for compatibility; the keyring format starts with
an authenticated version byte and key id. A KMS encryption context is logged by
CloudTrail in clear, so it may carry only opaque ids (STO-017).

**Don't:** reuse the session key for the vault; move the token endpoint or client
id out of the ciphertext; drop the row binding from the associated data; write a
refreshed grant unconditionally; delete a row because it failed to decrypt.

<a id="sto-016"></a>

## STO-016 — Seizu's dynamic client registrations are stored encrypted, one per issuer and redirect URI

**Applies to:** `oauth_clients`, migration `0018_oauth_clients`,
`token_vault.save_client` / `load_client` / `find_client`

One row per authorization server and client id, with the redirect URI it was
registered for. Secret, auth method and redirect URI are one ciphertext under
the vault keyring, associated data naming issuer and client id; a registration
whose contents disagree with its row is refused.

**Why:** Pomerium binds each refresh token to the client that received it, so a
registration per user would grow without bound and losing one would strand its
grants. The secret spends every refresh token issued to the client. The content
check stops a repointed row redirecting the next authorization response.

**Don't:** register per user or connection; store the secret in clear; drop the
content check.

<a id="sto-017"></a>

## STO-017 — KMS seals each value under its own data key, with a context that names only purpose and deployment

**Applies to:** `reporting/services/encryption.py` (`KMSEnvelopeCipher`,
`MigratingCipher`, `check_kms`), `SESSION_TOKEN_KMS_KEY_ID`,
`DELEGATED_TOKEN_KMS_KEY_ID`, `DELEGATED_TOKEN_KMS_CACHE_*`, the opened-value
cache in `token_vault.py`, `reporting/commands/reseal_vault.py`

Each purpose may use AWS KMS: `encrypt` seals with AES-256-GCM under a fresh
`GenerateDataKey` key, carried wrapped in an authenticated header
(`0x02 || len || wrapped`); `decrypt` calls `Decrypt` naming the configured key.
One key setting per purpose.

- **A data key per value**, not one unwrapped at boot: IAM and CloudTrail then see every use, so revoking a role takes effect immediately and access can be split per purpose. Volume stays bounded (cookies open only on `/api/v1/auth/*`; vault reads are cached).
- **Not plain `Encrypt`:** the associated data (users, proxies, resources) would become encryption context, logged in clear, and plaintext would be capped at 4 KB.
- **Context is purpose and deployment only** — what a policy needs to split web (both purposes) from worker (`delegated-token`) and production from staging. Row identity stays in the local seal.
- **`Decrypt` always names `KeyId`.** Otherwise someone with database write access could store a grant wrapped under their own key (granting Seizu's role use of it), with a `token_endpoint` of their choosing. KMS rotates material under a stable id, so no key list is needed; moving keys is a one-off migration.
- **Outages are `CipherUnavailable`, never `DecryptionError`**, which would clear cookies (401) and mark grants for reconnection — signing everyone out on a transient throttle.

**Moving data:** cookies aren't migrated (switching signs browsers out once).
`MigratingCipher` opens keyring (format 1) and KMS (format 2) rows by first byte
while both are configured, and `reseal_all` rewrites the rest — grants
conditional on revision, registrations on the exact ciphertext read (a stale
registration would be reused on reconnect). It goes row by row, reading only
identities, because concurrency would compete with live traffic for the KMS
quota; it is safe to stop and rerun.

**Opened values are cached** per process for `DELEGATED_TOKEN_KMS_CACHE_SECONDS`
(a twenty-call turn was twenty `Decrypt`s against an account-wide quota). The
cache is not a source of truth, so it needs no invalidation: the row is still
read on every load; an entry is used only for byte-identical associated data and
ciphertext, so any write or ownership change misses and reaches KMS; entries are
written only after a decrypt or an accepted write. The cost is a grant held in
memory for the TTL; the side effect is surviving a short KMS outage. Keyring
vaults (free to decrypt) and session cookies (new ciphertext each refresh)
don't cache.

**Don't:** serve a cached value without reading the row or for another
ciphertext; cache a conditional write before it is accepted; re-seal
unconditionally; put associated data, user ids or URLs in the context; call
`Decrypt` without `KeyId`; map any KMS error other than
`InvalidCiphertextException`/`IncorrectKeyException` to `DecryptionError`; or
give the worker `SESSION_TOKEN_KMS_KEY_ID`.
