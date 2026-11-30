# Report store decisions (`STO`)

Decisions about how reports, versions and related entities are persisted. For
database configuration see the [backend install docs](../../install/backend.md);
for breaking migrations see the [upgrade guide](../../install/upgrading.md).

Primary code: `reporting/services/report_store/`.

## STO-001 — The persistence backend is selected behind `get_store()` — superseded by STO-005

**Superseded by:** STO-005. Seizu exposed DynamoDB and SQL implementations through one backend-neutral report-store facade.

## STO-002 — DynamoDB report-list records duplicate report metadata — superseded by STO-005

**Superseded by:** STO-005. DynamoDB list queries read a full metadata duplicate rather than the report's canonical metadata item.

## STO-003 — The DynamoDB spaces index is optional — superseded by STO-005

**Superseded by:** STO-005. Space report listing used an optional sparse GSI with a full-partition fallback.

## STO-004 — Alembic is the sole startup schema owner

**Applies to:** `report_store/migrations.py`, `reporting/migrations/versions/`

`SQLModelReportStore.initialize()` upgrades to head under a pg advisory lock so
concurrent workers don't race.

**Every operation must be inspector-guarded.** The baseline `0001` calls
`SQLModel.metadata.create_all` on a fresh database, so every later revision runs
against a schema that may already contain what it is adding. Verify against both
a fresh volume and an upgraded database. `0005_spaces.py` is the current
template.

**Test seam:** unit tests inject SQLite engines directly. Runtime settings do
not accept SQLite, but migration revisions must remain inspector-guarded so the
fast fresh/upgrade tests continue to exercise both starting shapes.

## STO-005 — PostgreSQL is the only application and checkpoint store

**Applies to:** `report_store/__init__.py`, `report_store/sql.py`,
`chat_graph.initialize_chat_checkpoints`, Compose, and persistence settings

The report-store facade remains stable for REST, MCP, CLI, and workflow callers,
but it constructs `SQLModelReportStore` directly. LangGraph checkpoints always
use `AsyncPostgresSaver`; the application and checkpoint databases remain
independently configurable because their retention, migrations, permissions,
backup, and restore policies differ.

This removes runtime backend selection rather than changing a default. Startup
rejects every removed selector and persistence-specific DynamoDB/offload
setting before initializing either database. Silently ignoring a legacy
setting could make an upgraded deployment accept traffic against an empty
PostgreSQL database, which is data loss disguised as a successful rollout.

PostgreSQL is part of the default development stack. Alembic remains the sole
application-schema owner (STO-004), and LangGraph owns its checkpoint schema
behind a PostgreSQL advisory lock. Runtime URLs must be PostgreSQL; injected
SQLite engines remain only as a fast unit-test seam.

The release boundary and backup/rollback procedure are documented under
"Migrating from DynamoDB to PostgreSQL" in the upgrade guide. Legacy checkpoint
history is explicitly disposable and is not copied into PostgreSQL.

## STO-006 — Plugin packages are immutable revisions over content-addressed blobs

**Applies to:** `PluginRecord`, `PluginVersionRecord`, `PluginBlobRecord`,
`PluginFileRecord`

PostgreSQL stores package manifests, indexed skills, file manifests, and SHA-256
addressed file bytes. Publishing creates one immutable revision atomically.
Blobs are shared between revisions and between plugins, so `delete_plugin`
collects the ones its deletion orphaned rather than cascading them.

**Why:** package files must remain byte-identical for MCP resource reads and
sandbox execution throughout a turn, while references and assets often repeat
unchanged between versions. Mutable filesystem paths would make a revision URI
lie after an edit, and copying every file into every revision would pay the full
package size for small metadata changes.

## STO-007 — Plugin seeds reference packages beside the YAML configuration

**Applies to:** `ReportingConfig.plugins`, `seed._seed_plugins`

Each plugin seed names a directory or ZIP relative to the YAML file, keyed by
its expected Seizu plugin ID. The seeder validates and installs it through the
ordinary package API, and content digests make repeat runs idempotent. Export
preserves declared sources but does not synthesize paths for other installs.

**Why:** binary references, executable scripts, and the package hierarchy do
not have a faithful or reviewable inline YAML representation. A relative source
keeps the package and configuration relocatable as one deployment artifact,
while the expected-ID key catches a package swapped into the wrong slot.

## STO-008 — Legacy skillset projection is single-writer at startup

**Applies to:** `SQLModelReportStore._migrate_legacy_skillsets`

PostgreSQL serializes the legacy-skillset-to-plugin projection with a
transaction advisory lock. Every Gunicorn worker still runs the idempotent
startup check, but only one may execute its check-and-create sequence at once.

**Why:** schema migration locking does not cover the data projection that
follows it. Two fresh workers can both observe a missing plugin and attempt the
same primary-key insert, turning an otherwise healthy multi-worker startup into
a worker boot failure.

## STO-009 — Production skillsets cut over through an explicit same-ID package

**Applies to:** `ReportingConfig.plugins`, `mcp_runtime.list_prompts_for_user`

A production skillset moves off the compatibility projection by seeding an
explicit Agent Plugin with the same skillset and skill IDs. Plugin prompts take
precedence while the legacy rows remain installed, so the packaged workflow can
be exercised in ordinary turns before the compatibility source is removed.
Legacy compatibility writes and deletion only update a package carrying the
projection ownership marker; after an explicit package takes over that ID, the
legacy surface cannot overwrite or delete it.

The plugin reserves its namespaced prompt before tool-dependency filtering. An
unavailable plugin skill is therefore absent rather than falling through to a
same-named legacy definition; listing and rendering always select the same
source.

**Why:** validating a differently named example package proves package mechanics
but not behavioral equivalence or fresh-install reconstruction. Same-ID shadowing
tests the real selection path while keeping the legacy definition as a rollback
until a package-only seed and end-to-end turn have both passed.

## STO-010 — Plugin edits are staged in the client and published as one package

**Applies to:** `POST /api/v1/plugins/{id}/publish`, `PluginPublishRequest`,
`read_plugin_blob`, `PluginEditor.tsx`

The editor loads a published revision, holds every edit in the browser, and
submits the complete package in one request. A file it did not change is sent as
its SHA-256 digest and resolved against blobs that plugin already stores; a
`base_revision` rides along and a stale one is refused with `409`.

**Why:** the server-side draft this replaced was written only when the author
pressed "Save to draft", so field edits were lost by ordinary back navigation,
and the draft was keyed by plugin ID alone — two authors editing one plugin
silently shared and clobbered it. Staging removes both: there is one submit, it
is atomic, and concurrency is one comparison rather than a second mutable copy
of the package. Digest retention is what makes it affordable — without it,
publishing a one-line edit would round-trip every asset through the browser.

Server-held drafts are not ruled out for the future; they are simply not part
of this shape. Anything that stores a partial package again has to answer what
this one answers: which identity owns the draft, and what happens to it when
the plugin is published from somewhere else in the meantime.

**Don't:** resolve a retained digest against any blob in the table — scope it to
the plugin, or a caller could attach content from a package it is not editing.

## STO-011 — Model profiles are versioned records with one enabled default

**Applies to:** `model_profiles`, `model_profile_versions`, migrations `0010`
and `0011`, `chat_sessions.model_profile_*`, `scheduled_chats.model_profile_id`

Model profiles use a mutable current record plus immutable version rows. A
partial unique index permits at most one default, and store mutations preserve
the stronger application invariant: when any enabled profiles exist, exactly
one is enabled and default. The first enabled profile is promoted automatically;
changing or deleting the current default is refused until another is selected.

Chat sessions store a nullable profile ID, selected reasoning effort, and lock
bit. Admission locks the row and fixes the profile family in the same transaction
as the first turn; later updates may change effort but not the family. Scheduled
chats store a nullable profile ID and use its default effort. Null means follow
the current default; it means environment configuration only while the catalog
has no enabled profiles. Run commands carry the resolved snapshot instead of a
foreign-key lookup.

**Why:** references need to survive a profile being disabled or deleted so the
next attempted run can ask for an explicit replacement, while an admitted run
must remain reproducible without depending on mutable catalog state. A database
constraint closes the concurrent two-default race; store checks supply the
exactly-one half that a partial index cannot express. Locking profile selection
inside admission prevents a concurrent session update from moving a turn to a
different model after its immutable command has been captured.

## STO-012 — Application identifiers are UUIDv7 strings

**Applies to:** `ReportStore.generate_id`, `report_store/sql.py`

Every server-generated application identifier uses a canonical UUIDv7 string.
Existing decimal identifiers remain valid because persisted and API identifier
fields stay strings; this changes generation only and requires no data rewrite.

**Why:** UUIDv7 preserves time-ordered identifiers without a per-instance
machine ID, and its canonical string representation crosses JSON/JavaScript
boundaries without integer precision loss. Snowflake identifiers required every
replica to coordinate a machine ID and were unsafe when consumers treated them
as JavaScript numbers.

Staying a string is not by itself enough for an identifier to survive the trip:
a route that constrains the *shape* of an id it accepts has to admit both forms,
because both address live rows and neither is written by hand. `STORE_ID_PATTERN`
in `reporting/schema/ids.py` is that rule, and every path, query and body field
carrying a store-minted id is validated against it rather than against a locally
written pattern.

## STO-013 — Gateway connection records are observations, not credentials

**Applies to:** `external_mcp_connections`, migration `0012`

Connection observations are keyed by Seizu user, proxy name, and a fingerprint
of the complete non-secret proxy configuration. They store a bounded status and
error code plus a UTC observation timestamp. Upserts reject older observations.
Only fresh operations change status; cached discovery does not establish a new
success. The API filters records against currently enabled per-user proxies.

**Why:** a headless discovery failure can hide every tool for a skill before a
tool-call error reaches the transcript. An in-memory flag would disappear with
the worker and remain invisible to the web process. The configuration fingerprint
prevents a renamed endpoint or changed identity mapping from inheriting the old
gateway's connected status. Timestamp-guarded upserts prevent delayed database
writes from replacing a newer observation.

No grant, service token, browser token, or raw gateway response is stored in
these rows; they only describe the last request. A user's delegated grant lives
in the token vault (STO-015, AGT-059).
Failure to persist a status is logged but cannot replay a successful tool call.

URL elicitation recovery (migration `0013`) adds up to eight validated URLs,
opaque elicitation IDs, and bounded plain-text explanations to an observation.
These are owner-only UI data, never model context or logs. URLs are hidden after
one hour and replaced on the next observation; the gateway must independently
expire its nonce and authenticate the browser. This bounds exposure in the UI
without assuming protocol URLs carry an expiry. Database copies/backups may
retain old recovery URLs, so these must never themselves authorize account
linking or carry access/refresh tokens. The configuration fingerprint and URL
origin validation apply again at read time.

## STO-014 — Elicitation groups are claimed together and bounded per owner thread

**Applies to:** `chat_elicitations`, migration `0014_chat_elicitations`

Each input request has an owner-scoped row; requests from one MCP result share a
group ID. Rows carry the original arguments, argument hash, proxy snapshot and
continuation state. Responses are decided once with a conditional update.
Execution locks and consumes all answered rows together, clearing stored response
values in that transaction. Expiry applies to accepted responses too.

Creation locks the owning interactive session before counting live requests:
eight per call, sixteen per turn, sixty-four per thread. Consumed rows count
until expiry. Session deletion removes its rows; the enabled chat elicitation
sweep deletes expired rows in bounded batches. Migration DDL is inspector-guarded
for fresh and upgraded databases (STO-004).

**Why:** independent claims could replay a multi-question continuation with only
some answers; independent cap checks let parallel workers exceed the UI bound.
Separating responses from public projections prevents a reload or stream replay
from disclosing them to model state. Clearing on claim narrows retention without
treating an uncertain remote outcome as permission to retry.

## STO-015 — Delegated grants are encrypted with their own key, behind a swappable cipher

**Applies to:** `delegated_tokens`, migration `0017_delegated_tokens`,
`reporting/services/token_vault.py`, `reporting/services/encryption.py`,
`DELEGATED_TOKEN_ENCRYPTION_KEYS`

**What a row holds.** One row per user, proxy and protected resource (AGT-059),
holding the key ID, the ciphertext, a revision, a refresh claim and timestamps.
The whole grant is one ciphertext, the token endpoint and client ID included.
The ciphertext's associated data names the row's owner, proxy and resource.
Writes after a refresh are conditional on the revision the writer read. A row
that no longer decrypts raises `VaultError` and is left in place. Listing a
user's grants selects only the metadata columns.

**Why the endpoint is encrypted:** a stored token endpoint in the clear lets
anyone with write access to the database send the next refresh, carrying the
refresh token and the client's secret, to an endpoint of their choosing.

**Why the associated data names the row:** without it, a ciphertext copied onto
another user's row decrypts as that user's grant.

**Why conditional writes:** the gateway rotates the refresh token on every use,
so an unconditional write from the losing worker would overwrite the winner's
live token with a revoked one.

**Why a random revision, not a counter:** a counter starts again at 1 when a
grant is deleted and connected again. A worker that read version 1 of the old
connection would then overwrite the new one with a token the user had revoked by
disconnecting. Each write stores a fresh random revision, so no earlier read can
match a later connection.

**Why a refresh claim as well:** conditional writes stop a lost update, but not
two processes spending the same refresh token. The losing process's
`invalid_grant` can arrive before the winner has written anything, so its reload
still finds the old grant and it reports the user disconnected. A gateway that
detects refresh-token reuse may also revoke the winner's new token. The claim is
a lease on the row (`refresh_claimant`, `refresh_claim_expires_at`), taken by a
conditional update, so it works on every process that shares the database. It
expires on its own, so a crashed holder delays the grant's next refresh by at
most one lease and never blocks it. It is not a database lock held across the
token request, which would pin a pooled connection for the length of a network
call.

**Why a row that won't decrypt is kept:** a removed key or a damaged row is an
operator problem. Deleting the row would turn it into silent loss of the user's
connection.

**The key is not `SESSION_TOKEN_ENCRYPTION_KEY`.** The two could share one key,
separated by associated data as the session and OAuth state cookies already
are. Four operational differences rule it out:

- **Rotation cost.** Rotating the session key signs everyone out, which is
  cheap. Rotating a shared key would also make every stored grant unreadable,
  forcing each user to reconnect every gateway resource, so in practice it
  would never be rotated.
- **Who holds it.** Only the web service receives the session key. The Temporal
  worker needs the vault key, and sharing one would let it open and forge
  browser sessions.
- **Blast radius.** Cookie ciphertext sits in browsers and grants sit in the
  database; with one key, one leak opens both.
- **Versioning.** Cookies live for at most 18 hours, so a key swap is the whole
  rotation story. Grants live for months, so each row names its key and several
  keys decrypt at once, which is why the vault uses a keyring.

**The cipher is an interface.** `Cipher` is asynchronous, and each purpose gets
its cipher from a factory in `encryption.py`: `session_cipher`,
`delegated_token_cipher`. The factory is the only place a provider is chosen,
so an AWS KMS envelope cipher is added by returning it from a factory, with no
caller changing. The cookies keep their headerless `nonce || ciphertext` format
so cookies issued before the refactor still open. The keyring's format starts
with a version byte and the key ID, and that header is authenticated with the
associated data, so renaming the key ID cannot select a different key.

For KMS, encryption context plays the role of associated data, and CloudTrail
records it in plain text, so it may carry only opaque IDs, never an email. A
headerless cookie cannot be told apart from a framed one by its first byte, so
moving cookies to another provider needs a prefix at the cookie layer.

**Don't:**
- reuse the session key for the vault;
- move the token endpoint or client ID out of the ciphertext;
- drop the row binding from the associated data;
- write a refreshed grant unconditionally;
- delete a row because it failed to decrypt.

## STO-016 — Seizu's dynamic client registrations are stored encrypted, one per issuer and redirect URI

**Applies to:** `oauth_clients`, migration `0018_oauth_clients`,
`token_vault.save_client` / `load_client` / `find_client`

**What a row holds.** One row per authorization server and client ID, carrying
the redirect URI it was registered for. The secret, the authentication method
and the redirect URI are one ciphertext under the vault keyring, with associated
data naming the issuer and client ID. A registration whose decrypted contents
disagree with its row is refused.

**Why reuse one registration:** Pomerium binds every refresh token it issues to
the client that received it. A registration per user, or per connection, would
grow without bound at the gateway, and losing any one would strand exactly the
grants issued to it. One registration per issuer and redirect URI serves every
user.

**Why the secret is encrypted:** the client secret is what spends every refresh
token issued to that client, so it is as sensitive as all of those grants
together.

**Why a repointed row is refused:** without the content check, someone able to
change a row's redirect URI could have the next connection's authorization
response sent to an address of their choosing.

**Don't:**
- register per user or per connection;
- store the client secret in the clear;
- drop the check that a registration's contents match its row.
