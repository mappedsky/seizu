# Agent Guidelines

Guidance for Claude Code (claude.ai/code) when working in this repository.

## What is Seizu?

Seizu (星図) is a configuration-driven reporting platform for Neo4j graph data.
Its runtimes:

- **Web app** (`reporting/`) — FastAPI (ASGI, Gunicorn + UvicornWorker) serving the React frontend, the REST API and the MCP endpoint.
- **Temporal worker** (`reporting/temporal_worker.py`) — configurable workflows and their schedules, scheduled chats, **interactive chat turns**, the session reaper and remediation reconciliation.
- **Cartography sync worker** — an image built in its own repository, on its own task queue, running cartography modules (WF-026).
- **Trivy worker** — likewise, scanning container images (WF-027).
- **CLI** (`seizu_cli/`) — a Typer client of the REST API.

## Decision logs — read before changing these areas

This file says *what* the system does and *where* it lives. *Why* lives in
`docs/root/dev/decisions/`, one log per area, with a stable ID per decision
(`SBX-004`). Most entries exist because the obvious alternative was tried and
measured, so **scan the area's index and read the relevant entries before
changing that area**, and cite IDs rather than restating the reasoning.

| Log | Read before touching |
|-----|----------------------|
| [`chat-context.md`](docs/root/dev/decisions/chat-context.md) (`CTX`) | Context windows, trimming, compaction, prompt caching, token/cost budgeting |
| [`chat-agent.md`](docs/root/dev/decisions/chat-agent.md) (`AGT`) | Chat tools, confirmation, progressive disclosure, sub-agents, orchestration, budgets, headless runs, scheduled chats, turn delivery, skills, external MCP |
| [`sandbox.md`](docs/root/dev/decisions/sandbox.md) (`SBX`) | `sandbox__*` tools, sandbox lifecycle, oversized results, session memory, providers |
| [`spaces.md`](docs/root/dev/decisions/spaces.md) (`SPC`) | Space membership, visibility invariants, the overview pointer |
| [`report-store.md`](docs/root/dev/decisions/report-store.md) (`STO`) | Record shapes, SQL migrations, plugin storage, encryption and the token vault |
| [`workflows.md`](docs/root/dev/decisions/workflows.md) (`WF`) | Temporal pipelines, cartography sync, remediation isolation and PR lifecycle, graph sync |
| [`query-validation.md`](docs/root/dev/decisions/query-validation.md) (`QV`) | The Cypher validator and its fuzzing corpus |
| [`authentication.md`](docs/root/dev/decisions/authentication.md) (`AUTH`) | Identity resolution, issuer handling, OIDC guards, the dev IDP and gateway |
| [`frontend-state.md`](docs/root/dev/decisions/frontend-state.md) (`UI`) | React state shape, StrictMode, effects and the `set-state-in-effect` rule |
| [`graph-engines.md`](docs/root/dev/decisions/graph-engines.md) (`GE`) | Anything that differs between Neo4j and ArcadeDB, the engine setting, plan reading, the dev ArcadeDB |

**Every decision is its own file, at a path its ID determines:**
`AGT-008` is `docs/root/dev/decisions/agt/agt-008.md`. Open the cited ID's file
directly; each area page above is an index of its entries to browse from. When
you make a decision worth keeping, add an entry there (format in the
[log index](docs/root/dev/decisions/index.md)) rather than growing this file or
a docstring, then run `python3 scripts/decision_logs.py --fix` to add its index
row (the `decision-logs` pre-commit hook checks this).

### Rationale belongs in the logs, and nowhere else

| Surface | Carries | Never carries |
|---------|---------|---------------|
| `docs/root/dev/decisions/*.md` | Why the choice was made, what was measured, which alternative failed, what breaks if it is reversed | — |
| Docstrings and code comments | What the code does, what it guarantees, what a caller must not do, non-obvious mechanics | Postmortems, incident history, measurements, "this used to…" |
| `reporting/settings.py` comments, `.env.example` | What the setting controls, its units, how to choose a value, what happens at `0`/empty | The history of the default, benchmark figures, the bug that prompted it |
| `docs/root/install/*.md`, README | What an operator must know to run, configure and troubleshoot it | Design justification, alternatives considered, internal measurements |
| This file (`AGENTS.MD`) | What the system does and where it lives | Extended reasoning — one clause of intent, then the decision ID |

**Cite, don't restate.** One sentence plus the ID (`AGT-021`) is the whole
allowance. A comment saying what a line must not become is *what*, not why, and
belongs in the code:

```python
# Fitted against the ceiling: the window must hold whatever the model may
# return. What is reserved is a different number (AGT-021).
```

Likewise, don't list endpoints, env vars or settings defaults here: the route
modules (or `/api/docs`, `make generate_openapi`), `reporting/settings.py` and
`.env.example` are the sources of truth.

## Running commands

Run the app and its tests through `docker compose run --rm <service>`: the image
is the environment the services actually run, and a hand-installed host copy
drifts from it silently.

**Backend (`seizu`):**
```bash
docker compose run --rm --no-deps seizu uv run --frozen --no-sync pytest tests/unit
docker compose run --rm seizu uv add [--dev] <package>
docker compose run --rm seizu uv lock          # after editing pyproject.toml by hand
docker compose build seizu                     # REQUIRED after any dependency change
```

**Frontend (`seizu-node`):**
```bash
docker compose run --rm seizu-node bun add <package>
docker compose run --rm seizu-node bun run test:ci                       # all tests
docker compose run --rm seizu-node bun test src/path/to.test.tsx --watchAll=false
docker compose run --rm seizu-node bun run type-check
```

Gotchas:

- **Run the full frontend suite through `test:ci`**, never bare `bun test`: per-test wall time grows over the shared Bun process, and only that script raises the timeout (`bunfig.toml` and `jest.setTimeout()` can't).
- **A dependency change needs a rebuild, not a `uv sync`.** The environment lives in the image and `run --rm` discards the container, so a sync "succeeds" and the package is gone — surfacing later as a `ModuleNotFoundError`. After `uv add` or any `pyproject.toml`/`uv.lock` edit, `docker compose build seizu` (or `make build`), then `docker compose up -d --force-recreate` for running services. Same for `seizu-node`. Commit `pyproject.toml` + `uv.lock` together.
- **Releases younger than a week are invisible.** `exclude-newer` (uv) and `minimumReleaseAge` (bun) hold resolution to versions at least seven days old. For an urgent fix, exempt that one package (`exclude-newer-package` / `minimumReleaseAgeExcludes`) rather than shortening the window.

**Lint runs on the host** (the `seizu` container has no git): `pre-commit run --all-files` or `make lint`. The mypy hook (`scripts/run_mypy.sh`) builds `.venv/` from `uv.lock` itself, needing only `uv` on PATH, and must keep `--no-install-workspace` (the wheel force-includes the built frontend). Letting `uv` build that venv is fine; installing packages on the host by hand is not.

**Docs (Sphinx):** an isolated venv under `docs/.venv` from `docs/requirements.txt`, bootstrapped by `make docs` (`docs/build.sh`). Sphinx is **not** in `pyproject.toml` — don't add it there.

**Git:** never push to `master`. Push feature branches and open a PR.

**Makefile shortcuts:**
```
make build / test / test_unit / test_frontend / lint / docs
make schema             # regenerate schema/reporting-schema.json, openapi.json, sandbox-protocol-v1.json
make generate_openapi   # export schema/openapi.json (no running server)
make generate_client LANG=go
make seed_dashboard [ARGS="--force|--dry-run|export"]
make auth_enable / auth_disable                   # local Authentik
make external_mcp_enable / external_mcp_disable   # dev MCP servers behind the local Pomerium gateway
make kms_enable / kms_disable                     # local KMS emulator for session + vault encryption
make s3_enable / s3_disable                       # Trivy reports through a local S3 server
make plugin_enable PLUGIN=<dir> / plugin_disable / plugin_reload   # run a workflow plugin's local checkout
make reseal_vault                                 # re-seal vault rows under the current key
make apoc_enable / apoc_disable                   # APOC for validator deep testing
make neo4j_current / neo4j_latest / arcadedb      # the dev graph database (then make down && make up)
make test_graph_live                              # validator + per-engine live tests on the selected graph
make sync_cve / sync_aws / sync_github / sync_crowdstrike / sync_k8s   # manual cartography runs
make chat_harness USER_ID=<id> ARMS="baseline KEY=VALUE" [SAMPLES=4] [TURNS=2]
```

**Measuring chat agent changes:** use `scripts/chat_harness.py` (multi-sample,
medians and ranges, summed across turns), never single runs ([CTX-009](docs/root/dev/decisions/ctx/ctx-009.md)).
`scripts/plan_probe.py` measures plan shape and `scripts/budget_probe.py` a
phase's reserved-vs-actual. When counting stream-derived metrics, de-duplicate
subagent details on `detail_id` — each is re-emitted with the whole children list.

## Dev stack

Adjacent-service config lives in `.config/`. `.config/setup.sh` (run by
`make up`) copies `.config/dev/` → `.compose/` **only if the destination doesn't
exist**, so to apply a source change copy it manually or delete the destination.
New env vars go in `.env.example`.

| Service | Role |
|---------|------|
| `seizu` | FastAPI backend + static frontend (`:8080`) |
| `seizu-node` | Bun dev server (`:3000`) |
| `seizu-temporal-worker` | Temporal worker (see above) |
| `seizu-cartography-worker` | Cartography sync activity worker (published image; `CARTOGRAPHY_WORKER_IMAGE` overrides) |
| `seizu-trivy-worker` | Container image scan worker (published image; `TRIVY_WORKER_IMAGE` overrides) |
| `temporal` | Temporal dev server, in-memory (UI `:8233`) |
| `neo4j`, `postgres`, `sqs` | Graph DB (Neo4j, or ArcadeDB after `make arcadedb`), application + checkpoint store, ElasticMQ |
| `authentik-*` | OIDC provider (`auth` profile, `:9000`) |
| `external-mcp-*` | Pomerium gateway + dev MCP servers (`external-mcp` profile) |
| `kms` | local-kms (`kms` profile) |
| `s3` | moto, for Trivy reports (`docker-compose.s3.yml` overlay) |
| `cartography` | Manual sync runs (`nostart` profile; entrypoint is already `cartography`) |

Reset volumes: `docker compose down && docker volume rm seizu_neo4j_data seizu_postgres_data && docker compose up && make seed_dashboard`.

**Dockerfile stages:** `base` → `dev` (all groups; compose `target: dev`); `nodebuilder` (builds the frontend); `production` (`--no-dev` + built frontend; what `publish.yml` ships).

## Architecture

### Frontend (`src/`)

React 19 + TypeScript + Bun + Material-UI + MUI X Charts + `@xyflow/react`.
Renders under `<StrictMode>`, and `@eslint-react/set-state-in-effect` is an
**error**: a value that follows a prop, route parameter or fetched result is
computed during render, not copied into state by an effect;
`src/hooks/useAsyncResource.ts` packages the common shape ([`UI`](docs/root/dev/decisions/frontend-state.md)).

- **Contexts:** `config.context.ts` (`GET /api/v1/config`), `authConfig.context.ts` (gates API calls until a token exists), `auth.context.ts` (in-memory access token only), `features.context.ts` (`useFeature('x')`).
- **Feature flags** follow one path: `settings.<X>_ENABLED` → `features.<x>` in `GET /api/v1/config` → `useFeature('x')`.
- **Auth:** `src/api/authClient.ts` (BFF wrappers; `X-Seizu-Csrf` on mutating calls) and `src/components/AuthProvider.tsx` (refresh on mount and before expiry; retries a `503` rather than logging out; dedupes concurrent refreshes; replays a `401` once through `src/api/bearerRetry.ts`, and shows `SessionExpiredBanner`, or `SignInPage` on a first load, rather than leaving for the login by itself, [AUTH-005](docs/root/dev/decisions/auth/auth-005.md)).
- **API hooks** live in `src/hooks/` (`useCypherQuery`, `useReportsApi`, `useQueryHistory`, …).
- **Reports:** `components/ReportView.tsx` renders a report, resolving panel `cypher` against `report.queries`; panels in `components/reports/`. Keep the `Report` interface in `src/config.context.ts` in sync with the Pydantic `Report` in `reporting/schema/reporting_config.py`.
- **Query console** (`pages/QueryConsole.tsx`): a question is one structured model call plus one validator-driven repair, never a chat session ([AGT-058](docs/root/dev/decisions/agt/agt-058.md)), and asking and editing share one box with no modes ([UI-007](docs/root/dev/decisions/ui/ui-007.md)). History is grouped into queries whose ids the console mints ([STO-023](docs/root/dev/decisions/sto/sto-023.md)).
- **Chat** (`pages/ChatInterface.tsx`, transport in `src/api/chatTransport.ts`) — see Chat below.
- **User identity:** `<UserDisplay userId>` / `<UserAvatar name>`. **Never** display raw user ids or `sub` in the UI.

### Backend (`reporting/`)

FastAPI on Python 3.14 (`.python-version`, matching the image). The published
packages support 3.12, so mypy targets 3.12 and CI also runs the unit suite on
it. All I/O is async (neo4j async driver, async SQLAlchemy over asyncpg). A sync
Neo4j driver exists only for CyVer validators, via `asyncio.to_thread`.

- `app.py` — `create_app()`; routers, security headers, SPA fallback, and the pure-ASGI MCP/auth/CSRF middlewares.
- `settings.py` — all configuration, from env, each setting documented inline.
- `routes/` — REST routes, all under `/api/v1/*`. Versioned entities expose `GET …/{id}/versions[/{n}]`.
- `authnz/` — `get_current_user` → `CurrentUser(user, jwt_claims, permissions)`; `require_permission(...)`; `permissions.py` holds the `Permission` enum and built-in roles.
- `services/` — business logic shared by REST, MCP and chat; `schema/` — Pydantic models.

### Query validation (`reporting/services/query_validator.py`)

`validate_query()` → `ValidationResult(errors, warnings)`; errors block,
warnings never do. Layers: `EXPLAIN` read-only check; a guard against
`LOAD CSV`, `USE`, admin/catalog commands and dangerous function namespaces;
every `CALL` matched against an allowlist (extend with
`QUERY_VALIDATOR_ALLOWED_PROCEDURES`); CyVer schema/property warnings
([`QV`](docs/root/dev/decisions/query-validation.md)). A query that does not
plan gets warnings read from its text instead (`query_hints.py`), never CyVer's,
which runs queries built from it (GE-007).

**Every attack vector you try** — blocked or not — gets a row in
`tests/data/query-fuzzing.csv` and an assertion in
`tests/unit/reporting/services/query_validator_test.py`. If it isn't blocked,
fix the validator first, then prove it with the test (QV-004).

### Graph engines (`reporting/services/graph_engine.py`)

The graph is Neo4j or ArcadeDB (over Bolt), named by `GRAPH_DB_ENGINE` and
checked against the server before its first query (GE-001). Code stays
engine-neutral where both answer alike; everything that differs (the default
procedure allowlist, property-key queries, plan reading and the index lookups
ArcadeDB's fallback plans leave out, warnings derived
from the plan, the kind of error behind a message ArcadeDB's production mode
withholds, the dialect note for model prompts) lives in that one module.
Results carry element ids, never integer ids (GE-002). A change touching the
graph is run with `make test_graph_live` on both engines. Docs:
`docs/root/install/graph-engines.md`.

### CLI (`seizu_cli/`)

`python -m seizu_cli` with `--api-url`, `--token`, `--credentials-file`,
`--config-file`; conf at `~/.config/seizu/seizu.conf`; `seizu login` uses the
device authorization grant. Inside the container, prefix commands with
`uv run --frozen --no-sync python -m seizu_cli --api-url http://seizu:8080`.
Prefer `make seed_dashboard` for seeding/export. Docs: `docs/root/install/cli.md`.

### MCP server (`reporting/services/mcp_server.py`)

Served at `/api/v1/mcp` (`MCP_ENABLED`), Streamable HTTP via `_MCPMiddleware`,
on the **`mcp` 2.x** SDK (don't pin back under `<2`).

- **Auth:** `_MCPAuthMiddleware` validates bearer tokens with the shared `authnz.validate_bearer_token()` and sets `ContextVar`s for the caller's permissions and `CurrentUser`; handlers read those rather than the SDK `ctx`.
- **Shared runtime:** list/call/prompt logic is in `services/mcp_runtime.py`, shared by the MCP transport and the chat agent. Tests reach handlers through `tests/unit/reporting/services/mcp_dispatch.py`.
- **Tool names:** `{group}__{action}` (built-ins) or `{toolset}__{tool}` (user-defined).
- **Built-ins** live in `services/mcp_builtins/`, one module per group, sharing the REST service layer and mirroring its permissions. To add a group: export `GROUP_DEF: BuiltinGroup`, append it to `_GROUPS` in `__init__.py`, and name it in the group lists in `settings.py`, `.env.example` and `backend.md`. An unset `MCP_ENABLED_BUILTINS` enables every group.
- **The toolset catalog** (`services/toolset_catalog.py`) merges built-in, external MCP and user-defined toolsets for REST and the `toolsets__*` tools alike; external tools are listed over MCP but never callable there ([AGT-064](docs/root/dev/decisions/agt/agt-064.md)).
- **Toolsets/tools** are user-managed, versioned, Cypher-backed tools; their Cypher is validated (writes blocked) on save. Docs: `docs/root/install/mcp-toolsets.md`.

### Agent plugins (`services/plugin_packages.py`, `routes/plugins.py`)

Agent Plugins 1.0.0 packages are the only place a skill is stored (STO-022).
`parse_package` is the single validator for every entry point and returns
diagnostics rather than raising; `plugin_authoring.py` publishes for REST and MCP
alike, and edits one skill by rewriting its files and publishing the package.

- Storage is immutable revisions over shared content-addressed blobs (STO-006); edits are staged client-side and published whole against a `base_revision` (STO-010).
- The `plugins__*` tools author skills as well as install packages. `skills:render` is separate from `plugins:*`.
- `allowed-tools` is a dependency declaration, not a grant (AGT-061), named `mcp__<server>__<tool>` with Seizu's own as `mcp__seizu__…` (AGT-042).
- Skill scripts run only via `sandbox__run_script`, and rendering a skill never provisions a sandbox for anyone without `sandbox:delegate` (SBX-017, SBX-018).
- Docs: `docs/root/install/agent-plugins.md`.

### External MCP proxies (`services/external_mcp.py`, `external_mcp_oauth.py`)

`MCP_EXTERNAL_PROXIES` configures SSE / Streamable HTTP servers for the chat
agent; their tools are namespaced `ext__<proxy>__<tool>` and never re-exported
from Seizu's own endpoint. The web service and Temporal worker need the same
config and secrets.

- **Per-user isolation:** every discovery/call builds a new transport for exactly one `CurrentUser`. Never pool transports or delegated identity headers across users; discovery caches key on the user (AGT-038).
- **Tool listings** (`services/external_mcp_listings.py`) are stored per user and refreshed behind use ([AGT-065](docs/root/dev/decisions/agt/agt-065.md)).
- **Per-user auth** is `auth_mode: user_oauth`: each user connects a gateway once from Chat Connections and Seizu stores that grant in the vault ([AGT-059](docs/root/dev/decisions/agt/agt-059.md), [AGT-060](docs/root/dev/decisions/agt/agt-060.md)). No failure ever falls back to another credential. Never delegate Seizu's local user id.
- **Confirmation** is per tool: local override list, then MCP annotations, then the proxy's `require_confirmation` (AGT-010).
- **The vault** encrypts grants under `DELEGATED_TOKEN_ENCRYPTION_KEYS` or KMS. Ciphers come only from the factories in `services/encryption.py` (STO-015, STO-017). A KMS outage is `CipherUnavailable` (503), never `DecryptionError`, and must not clear a cookie or mark a grant for reconnection.
- **Dev:** every MCP server sits behind Pomerium (`make external_mcp_enable`), signing in through Authentik (AUTH-004).
- Docs: `docs/root/install/external-mcp.md`, `docs/root/install/kms.md`.

### Chat (`services/chat_graph.py`, `routes/chat.py`)

A LangGraph assistant at `/api/v1/chat/*`, gated by `CHAT_ENABLED` (which
implies a reachable Temporal server). `CHAT_LLM_PROVIDER=mock` is keyless and
deterministic; anything else goes through LiteLLM, so the model surface is
LiteLLM's. Docs: `docs/root/install/chat.md`.

- **Turns run on Temporal** (`services/chat_turns.py`, `temporal_workflows/chat_turn.py`): admit a turn (idempotent, one running turn per thread), then attach to its append-only event log. Disconnecting does not stop a turn. **Read [AGT-008](docs/root/dev/decisions/agt/agt-008.md) before changing admission, streaming, the log or timing.**
- **Orchestration** (`services/chat_orchestrator.py`): route → plan (a validated DAG, AGT-020) → dispatch → verify → synthesize. Interactive turns fan independent steps out as Temporal activities (`chat_step_fanout.py`, `chat_step_worker.py`; AGT-018); steps can map over an earlier step's output (AGT-023, AGT-027).
- **Sub-agents** (`services/chat_subagent.py`, `agent__delegate` in `mcp_builtins/agent.py`): the agent answering the user can run a task as a separate full agent, which is a plan step's loop with a synthetic step. One level only: a step or sub-agent cannot start another. **Read [AGT-068](docs/root/dev/decisions/agt/agt-068.md) before changing either loop.**
- **Reaching tools:** under progressive disclosure every agent starts with `CHAT_CORE_TOOLS` and the sandbox, and loads skills for the rest. A tool no skill declares is unavailable, and never named to a model (`chat_graph.reachable_tools`, [AGT-069](docs/root/dev/decisions/agt/agt-069.md)).
- **Models** (`services/chat_models.py`): a `ModelSpec` is resolved per call; output ceilings and reasoning effort are derived from the model, never constants (AGT-019, AGT-043). Reasoning effort goes through `model_kwargs` as `reasoning_effort`, at a level the model accepts (`reasoning_kwargs`) — never send `thinking` directly. A tool-calling message must be replayed with its reasoning (`reasoning_content`, `thinking_blocks`) intact in `additional_kwargs` ([AGT-067](docs/root/dev/decisions/agt/agt-067.md)).
- **Budgets** (`services/chat_budget.py`): a run is budgeted in cost; reservations are authorizations sized from observed output, and contention waits rather than ends the run (AGT-021, AGT-022, AGT-024, AGT-025, AGT-030).
- **Context** (`services/chat_context.py`): budgeted in tokens against the model's window; history is compacted, not truncated; volatile content goes last ([`CTX`](docs/root/dev/decisions/chat-context.md) — several rules look arbitrary and are not).
- **Tracing** (`services/telemetry.py`): OTLP, off unless `TELEMETRY_OTLP_ENDPOINT` is set, content-free unless `TELEMETRY_RECORD_CONTENT`; never load-bearing (AGT-026).
- **Details block** (`src/components/ChatTurnDetails.tsx`, model in `src/utils/chatDetails.ts`): Plan, Tool calls and Thinking tabs, fed by `detail` stream events and filed by `phase`/`step_id` ([AGT-044](docs/root/dev/decisions/agt/agt-044.md), [AGT-066](docs/root/dev/decisions/agt/agt-066.md)). The planner's and steps' thinking is stored in `chat_step_thinking`, never in a step's result (`services/chat_step_thinking.py`, [AGT-071](docs/root/dev/decisions/agt/agt-071.md)).
- **Message tags** (`services/chat_messages.py`): `MessageTag` excludes messages from model context without deleting them (AGT-003); creation timestamps are stamped by the `ChatState.messages` reducer.
- **Thread ids** are namespaced server-side by user (`namespaced_thread_id`, AGT-004); history persists in `langgraph-checkpoint-postgres`.
- **Permissions:** `chat:use`, `chat:tools:call`, `chat:skills:call`, `chat:bypass_permissions`, plus the underlying MCP permission. Chat calls `mcp_runtime` with `chat_safe_only=True` and **fails closed** — a new write/delete tool is hidden from chat until deliberately exposed ([AGT-001](docs/root/dev/decisions/agt/agt-001.md); document any no-confirmation exception there).

### Headless runs and scheduled chats

`services/agent_run.py:run_agent_session()` wraps `headless_chat.run_headless_chat()`
for scheduled chats and the `agent_chat` workflow activity. Headless runs
execute as the stored creator, and confirmation bypass is permission-based
(`chat:bypass_permissions`, audit-logged) — **don't weaken without explicit
sign-off** ([AGT-006](docs/root/dev/decisions/agt/agt-006.md)).

Scheduled chats (`/app/scheduled-chats`, `chat:schedule`) are per-user,
versioned, and run on Temporal Schedules reconciled by
`services/chat_schedules.py` over the shared `schedule_reconciler.py`;
workflows in `temporal_workflows/scheduled_chat.py`. Their sessions are not
ordinary chat sessions (AGT-007). Docs: `docs/root/install/chat-schedules.md`.

### Sandbox (`services/mcp_builtins/sandbox.py`)

`chat_only` built-ins (`sandbox:delegate`, `SANDBOX_ENABLED`) that run Python,
shell commands and file work in an isolated sandbox, for every chat agent
directly (SBX-016). Oversized tool results are saved there as files (`fit_tool_result`,
SBX-002), and agents that share it keep separate Python variables (SBX-024). **Read [`SBX`](docs/root/dev/decisions/sandbox.md) before
changing the lifecycle or result-file routing.** Docs:
`docs/root/install/sandbox.md`.

- **Backend:** the `SandboxBackend` protocol (`services/sandbox_backend.py`); `open_backend` is the single swap point, dispatching on `SANDBOX_PROVIDER` (`e2b`, or `bedrock` in `sandbox_bedrock.py`). The Bedrock image is built outside this repo to the `seizu-sandbox/1` protocol (`sandbox_protocol.py`, `docs/root/dev/sandbox-image-protocol.md`; SBX-021).
- **Lifecycle** (`services/sandbox_session.py`): one sandbox per conversation, suspended between turns (SBX-005). Callers write `sandbox_id` back **whenever the session opened**, empty string included (SBX-006); error paths call `abandon_sandbox_session()` (SBX-007). Result files live under `/home/user`, never `/tmp` (SBX-010).
- **Reaping** (`services/session_reaper.py`) retires idle *sessions*, deleting chat history, so it is off by default (SBX-011).
- **Testing:** patch `open_backend` with a context manager yielding a fake backend. A `MagicMock` standing in for one must have **every** protocol member assigned explicitly — `@runtime_checkable` reads members with `getattr_static`.
- **Coding agent** (`services/sandbox_agent.py`): provider-agnostic machinery for running a coding-agent CLI in a sandbox (`SANDBOX_AGENT_*`); on Bedrock it uses its own runtime (SBX-022).

### Temporal workflows (`reporting/temporal_workflows/`)

`ConfiguredWorkflow` (`configured_workflow.py`) runs ordered stages
sequentially, with parallel activities per stage that publish named outputs
consumable by later stages. Workflows are deterministic — **all I/O belongs in
`activities.py`** (WF-001). Each code-defined workflow in `workflow_registry()`
is its own top-level activity type (WF-002), may declare `config_fields`, a
`config_validator` and `requires_rows`, and is allowlisted by
`TEMPORAL_ENABLED_WORKFLOWS`. Docs: `docs/root/install/workflows.md`,
`docs/root/install/built-in-workflows.md`.

A run's errors (`services/workflow_run_errors.py`) are read from its activity results when it is
opened; a workflow that can complete with errors names them with `WorkflowSpec.item_errors`
([WF-033](docs/root/dev/decisions/wf/wf-033.md)). Rows dropped over a limit are such an error, unless the
activity sets `drop_extra_rows` (`temporal_workflows/row_limits.py`, [WF-034](docs/root/dev/decisions/wf/wf-034.md)).

**Workflow plugins** (`reporting/workflow_plugins.py` is the whole API;
`temporal_workflows/plugin_loader.py` loads them): installed distributions add
workflows through the `seizu.workflow_plugins` entry point group. Unrelated to
Agent Plugins, so always say "workflow plugin". Read the registry through
`workflow_registry()`, never at import time, and move `API_VERSION` when an
exported name changes incompatibly
([WF-025](docs/root/dev/decisions/wf/wf-025.md)). A plugin may keep its own
`plugin_<name>__` tables, migrated by the Temporal worker
([WF-028](docs/root/dev/decisions/wf/wf-028.md)), and offer their records to graph sync
([WF-031](docs/root/dev/decisions/wf/wf-031.md)). Docs:
`docs/root/dev/workflow-plugins.md`. To try an unreleased one, `make plugin_enable PLUGIN=<dir>`
(`scripts/dev_plugins.py`) runs its checkout in place of the installed version.

Housekeeping jobs (session reap, remediation reconcile, graph sync) run on
fixed-id Schedules built and reconciled by `services/fixed_schedules.py`; each
job's module only says whether it is on and how often.

**Activity modules** (`reporting/scheduled_query_modules/`) implement
`ModuleInterface` and are enabled by `WORKFLOW_ACTIVITY_MODULES`; their
`action_config_schema()` is served in `GET /api/v1/config`. A required boolean
config field must be `True` to validate (used for explicit acknowledgements).

**Cartography sync** is a bundled workflow plugin, `seizu-cartography-worker-plugin`.
It holds the module registry, which is the security boundary (WF-003). The image that
runs cartography, from `mappedsky/seizu-cartography-worker`, installs the same package
and enforces it, for its own version and the older ones it lists ([WF-026](docs/root/dev/decisions/wf/wf-026.md)). Change either in its
own repository; nothing here imports the plugin or lists cartography's modules. An option
that decides where credentials are sent is never a param: review new ones with "Adding a
module or param" in the plugin's `AGENTS.md`, and add their variables to the worker's
service in `docker-compose.yml`. To ship
another cartography, move the plugin in `uv.lock` and both cartography images in
`docker-compose.yml` together (`tests/unit/cartography_versions_test.py`). Docs:
`docs/root/install/cartography-sync.md`.

**Image scans** (`trivy_image_scan`) are a second bundled workflow plugin,
`seizu-trivy-worker-plugin`, run by the image from `mappedsky/seizu-trivy-worker`. Which
registries may be scanned and where reports go are that worker's settings, never workflow
fields; its version follows Trivy's and the plugin's does not
([WF-027](docs/root/dev/decisions/wf/wf-027.md)). The worker resolves a tag or a multi-platform index
to one platform's image first ([WF-032](docs/root/dev/decisions/wf/wf-032.md)). Recently scanned images are skipped
([WF-029](docs/root/dev/decisions/wf/wf-029.md)), and most rescans use a saved SBOM
([WF-030](docs/root/dev/decisions/wf/wf-030.md)). Docs:
`docs/root/install/trivy-image-scan.md`.

**CVE remediation** (`services/sandbox_remediation.py`, `remediation_tracking.py`):
the `cve_dependency_remediation` workflow drives two sandboxes so the GitHub
token never meets untrusted code, tracks its forks and PRs, and a reconcile
Schedule follows them up. **Read [`WF-005` – `WF-014`](docs/root/dev/decisions/workflows.md)
before touching credential handling or the PR lifecycle.** Docs:
`docs/root/install/cve-remediation.md`.

### Report store and configuration (`services/report_store/`)

PostgreSQL only (STO-005): `base.py` is the persistence contract, `sql.py` the
implementation, `__init__.py` the module-level API callers use. Ids are UUIDv7
strings (STO-012).

**Schema changes:** Alembic owns the schema at startup. Add a revision in
`reporting/migrations/versions/`; **every operation must be
inspector-guarded** and verified against both a fresh volume and an upgraded
database ([STO-004](docs/root/dev/decisions/sto/sto-004.md)). Unit tests may
inject SQLite engines; runtime accepts PostgreSQL only.

**YAML seed config** (`.config/dev/seizu/reporting-dashboard.yaml`, models in
`seizu_schema/reporting_config.py`, `ReportingConfig` lists the top-level keys).
Top-level `queries` are named Cypher that `cypher` fields may reference, and are
not served to the frontend. Seeding leaves existing items
unchanged unless content differs or `--force`, matches by name, and deletes
nothing. Run `make schema` after changing these models.

### Spaces (`services/spaces.py`, `routes/spaces.py`)

Spaces group reports; sub-spaces group reports within a space. Flat records
with no version history or access scope. Load-bearing invariants
([`SPC`](docs/root/dev/decisions/spaces.md)):

- A report filed in a space is public, **enforced in the store** (SPC-002).
- Membership never enters a version or `config`, or restoring a version would relocate the report (SPC-003).
- Cross-entity checks live in `services/spaces.py`, shared by REST and the `spaces` MCP group so they can't diverge; every mutating space tool is confirmation-gated, and a test asserts it (SPC-006).
- In YAML, an omitted `space` never unfiles a report (SPC-007).

Docs: `docs/root/install/spaces.md`.

### Graph sync (`services/graph_sync/`, `routes/graph_sync.py`)

Copies metadata of admin-enabled datasets (public reports, spaces, workflows,
toolsets, plugin skills, remediations) into Neo4j as `Seizu*` nodes, never
anything that runs or report contents (WF-018), gated by `GRAPH_SYNC_ENABLED`
and `graph_sync:*`. **Read [`WF-015` – `WF-022`](docs/root/dev/decisions/workflows.md)
before changing what is synced or how.**

- **Every write to a synced record calls `_enqueue_graph_sync` inside its transaction** (reports, spaces, workflows, toolsets, tools, plugins, remediation pull requests); a new writer must too, and `graph_sync_store_test.py` asserts each one does (WF-015). Writes to fields nothing syncs (run state, CI state) do not.
- A label's key and its links to other Seizu labels are one `NodeSpec` in `graph.py`'s `NODE_SPECS`; the upsert, delete, link, repair and schema Cypher are generated from it (`graph.statements()`). A new dataset adds specs, a projection, a store reader and its `sync.py` handlers. Workflow plugins declare datasets of their own tables instead (WF-031): look datasets up with `all_datasets()`, never at import time.
- Outbox rows carry identities only; a pass re-reads current state and upserts or deletes (WF-015).
- Projections copy an allowlist of fields and re-check `public` themselves; a new field also goes in the dataset's `synced` text the admin acknowledges, and in the upgrade notes, as enabled datasets copy it without asking again (WF-016).
- Only `Seizu*` labels and `SEIZU_` relationship types, and deletes pinned to them; cartography's ontology labels (`ONTOLOGY_LABELS`) are only ever matched, and remediations link only to `CVE` nodes their own repository reports, or that belong to none (WF-017, WF-021). `graph_test.py` reads the Cypher to hold this.
- All graph sync Neo4j I/O goes through `graph_sync/neo4j_client.py` and its own `GRAPH_SYNC_NEO4J_*` identity; `reporting_neo4j` has no write path (WF-019). That identity's role is the `GRANT` block in `docs/root/install/graph-sync.md`, held to the code by `graph_test.py`; a new label or relationship type goes there too (WF-022).
- Every node is keyed by `deployment_id` plus a named record id (never `id`), hangs from a `SeizuInstance` node by `SEIZU_RESOURCE`, and every statement matches on `$deployment_id`; `graph_test.py` holds this (WF-020).

Docs: `docs/root/install/graph-sync.md`.

**Report search** (`services/report_text.py`, `routes/search.py`, `reports__search`)
is PostgreSQL full text over `report_search_chunks`, filtered by the caller's
access in SQL ([STO-018](docs/root/dev/decisions/sto/sto-018.md)). Every write
that changes a report's name or config calls `_index_report_text` in its
transaction, under the report's row lock; bump `report_text.INDEX_VERSION` when
what is extracted changes. REST and MCP share `ReportSearchRequest`. Search terms never go in a
URL the UI builds, and are redacted from the access log and spans ([STO-019](docs/root/dev/decisions/sto/sto-019.md)).
`POST /api/v1/search` and `/search/suggest` (`services/search.py`, `report_store/resource_search.py`)
add the other kinds, each gated by its own list route's permission and matched on name and
description only, through a stored, trigger-kept `search_vector` ([STO-020](docs/root/dev/decisions/sto/sto-020.md)).
A background task the web app starts (`search_indexes.py`) fills it for older rows and builds its index
and autocomplete's optional `pg_trgm` ones concurrently, never in startup ([STO-021](docs/root/dev/decisions/sto/sto-021.md)).
A new searchable kind goes in `SOURCES`, `KIND_PERMISSIONS` (and `PARENT_KINDS` if it has a parent),
the frontend's `searchKinds.ts`, `search_indexes.SEARCH_COLUMNS` and `SEARCH_KEYS`, and a migration
adding its column and trigger.

### Authentication and RBAC

Two mechanisms resolve to the same `CurrentUser`:

1. **Cookie BFF** (browser): the backend runs OIDC code + PKCE; the refresh token lives only in an encrypted HttpOnly `seizu_session` cookie consumed only by `/api/v1/auth/*`; the access token stays in React state. `_CSRFMiddleware` requires `X-Seizu-Csrf: 1` on mutating requests carrying the cookie.
2. **Bearer JWT** (CLI, MCP, programmatic): `authnz.validate_bearer_token()` — JWKS, with optional RFC 7662 introspection for opaque tokens.

**Durable identity is `(iss, sub)` exactly as the token carries it.** Never
normalize or alias `iss` ([AUTH-001](docs/root/dev/decisions/auth/auth-001.md)).
In dev, everything reaches Authentik as `localhost:9000` via
`scripts/dev_oidc_loopback.py`; don't reintroduce `OIDC_INTERNAL_AUTHORITY`
there (AUTH-002).

**RBAC:** the role comes from the `RBAC_ROLE_CLAIM` JWT claim; built-in roles
(Admin ⊇ Editor ⊇ Viewer) live in `authnz/permissions.py`, user-defined roles in
the store. With `DEVELOPMENT_ONLY_REQUIRE_AUTH=false` every request gets
`ALL_PERMISSIONS`.

**Local Authentik:** `make auth_enable && make down && make up` (blueprint in
`.config/dev/authentik/blueprints/seizu.yaml`). Dev creds:
`akadmin/devpassword`, `developer/devpassword`. Docs: `docs/root/install/security.md`.

## Testing patterns

- **Backend:** pytest with `asyncio_mode = auto` in `tests/unit/reporting/`; all tests `async def`. Drive routes with `httpx.AsyncClient(transport=ASGITransport(app=cached_app()), base_url="http://test")` and override auth with `app.dependency_overrides[get_current_user]`. Reference: `tests/unit/reporting/routes/query_test.py`.
  - **`cached_app()`** (`tests/unit/cached_app.py`) shares one app per settings snapshot, since building one per test was most of a route test's time; overrides are cleared after each test. Call `create_app()` only for a second app whose overrides must coexist with the first's, or to test `create_app()` itself.
  - **A store test needing the real schema** takes the `sqlite_schema_engine` fixture (a copy of a schema built once per session), never its own `SQLModel.metadata.create_all`.
- **Frontend:** React Testing Library in `__tests__/` beside the component. The whole suite shares one Bun process, so mocks leak across files:
  - **`jest.mock('<module>', factory)` replaces the module for other files too**, and a non-exhaustive factory breaks *them*. Symptom: a spec passes alone and fails in `test:ci`, with a "not a function"/missing-element error in a file you didn't touch.
  - **Default to `jest.spyOn(module, 'export')` in `beforeEach` with `mockRestore()` in `afterEach`** (see `src/pages/__tests__/SpaceDetail.test.tsx`). Reserve `jest.mock` for modules mocked identically everywhere, and keep shared-module factories exhaustive.
  - **Spies can outlive their file** too, and a later `jest.clearAllMocks()` then makes the spied export return `undefined` — a stack trace in product code. A suite that relies on a hook's real implementation still stubs its siblings explicitly (see `SpaceDetailFetch.test.tsx`).

## Typing

Strict mypy (`check_untyped_defs`, `disallow_untyped_defs`). Annotate all
functions; fix type errors instead of `# type: ignore` (and remove existing ones
you touch); use `typing.cast` only for known-safe invariants.

## Branding

Deep-space observatory: dark navy canvas, starlight-blue primary, amber "ember"
warm accent. Tagline: "A star chart for your security graph." **Don't introduce
other brand colors or fonts.**

- **Colors:** `src/theme/brand.ts` is the source of truth — tokens, chart palette, tonal ramps and roles; `src/theme/palette.ts` builds the MUI palette from them. Import from there; extend `brand.ts` rather than hardcoding a shade. Severity colors go through `src/theme/severity.ts` (`severityOf`/`severityColor`), never a chart palette slot. `brand.contrast.test.ts` enforces contrast.
- **Typography:** wordmark Manrope 800 (logo only); display Instrument Serif; UI Inter (web app) / IBM Plex Sans (docs splash); mono JetBrains Mono. In the app use `fontFamilySans`/`fontFamilyMono`/`fontSizeMin` from `src/theme/typography.ts` — never a literal `monospace` or a size under the floor. The app bundles its fonts (CSP `default-src 'self'`).
- **Logo assets** are kept in two synced copies, `public/static/images/` and `images/` (`docs/root/images` symlinks to it): `favicon.svg`, `logo-horizontal-{white,black}.svg`, `logo-mark{,-light}.svg`. Mark geometry: `viewBox="0 0 140 140"`, orbit `r=54` at `(70,70)`, ticks at 12/3/6/9, nodes `(40,55)`,`(62,42)`,`(86,52)`,`(100,78)`,`(68,78)`,`(50,98)` with the amber anchor at `(62,42)`; below 24px drop the constellation.
- Docs mirror the tokens as `--brand-*` custom properties in `docs/root/_templates/splash.html`.

## Frontend style guide

Compose the shared list-view components rather than re-implementing markup.
Canonical examples: `pages/Toolsets.tsx` (list page), `ToolDetailDialog.tsx`
(detail dialog), `pages/ToolsetHistory.tsx` (version history).

- `components/ListTable.tsx` — search, filters, pagination, resizing, empty state; exports column types and cell `sx` helpers.
- `components/ListPageHeader.tsx` — h1 title + optional right-aligned action.
- `components/ListViewState.tsx` — loading/error gate.
- `components/RowMenu.tsx` — per-row overflow menu from a declarative `RowMenuAction[]`.
- `components/ConfirmDeleteDialog.tsx`, `components/DetailDialog.tsx` (+ `DetailSection`, `DetailCodeBlock`).
- `components/PageTitle.tsx` — names the browser tab. **Exactly one may be mounted at a time**; a page embedding `ReportView` passes `documentTitle` instead (UI-004).

Conventions not yet componentized:

- **Clickable names** that open a dialog: `<Typography sx={{ cursor: 'pointer', '&:hover': { textDecoration: 'underline' } }}>`, not `<Link>`.
- **Create dialogs:** `maxWidth="sm" fullWidth`; `<CircularProgress size={20} />` in the submit button while in flight; errors in an `<Alert severity="error">` atop `<DialogContent>`.
- **Version-history pages:** route `<entity>/:id/history`; columns Version/Saved/Created By/Comment/actions; current version bold with `"current"` in primary; one `RowMenu` Restore action, disabled on current, with comment `Restored from version ${version}`. Follow `ToolsetHistory.tsx`.
- **Columns and cells:** Latest Update / Updated By / Created By / Version / Status; dates via `new Date(v).toLocaleString()`; users via `<UserDisplay userId={...} />`.

## Keeping supporting files up to date

When changing the codebase, update as needed: `Makefile` (new targets),
`.github/workflows/` (CI), `Dockerfile`/`docker-compose.yml` (services, files,
env), `.pre-commit-config.yaml`, `pyproject.toml` + `uv.lock` (together, then
rebuild), `docs/` (user-facing changes — grep for removed items), `schema/`
(`make schema` after Pydantic changes), `.env.example` (env vars), the decision
logs (new decisions), and this file (new areas, conventions or tooling).
