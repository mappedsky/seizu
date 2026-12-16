# Sandbox decisions (`SBX`)

Decisions behind `sandbox__delegate`, the direct sandbox tools and the sandbox
session lifecycle. For how to configure and operate the sandbox, see the
[sandbox install docs](../../install/sandbox.md).

Primary code: `reporting/services/mcp_builtins/sandbox.py`,
`reporting/services/sandbox_session.py`, `reporting/services/sandbox_backend.py`,
`reporting/services/sandbox_bedrock.py`, `reporting/services/episodic_memory.py`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [SBX-001](#sbx-001) | The backend is a small protocol, not an E2B client |
| [SBX-002](#sbx-002) | Oversized tool results are routed to a file by size, never by the model's choice |
| [SBX-003](#sbx-003) | The sub-agent is bound a narrow tool set, not the catalogue |
| [SBX-004](#sbx-004) | Discovery follows `CHAT_LLM_PROGRESSIVE_DISCLOSURE` |
| [SBX-005](#sbx-005) | One sandbox per conversation, suspended between turns |
| [SBX-006](#sbx-006) | Only terminal resume failures create a replacement sandbox |
| [SBX-007](#sbx-007) | Error paths abandon the session; they do not destroy it |
| [SBX-008](#sbx-008) | Session memory carries receipts, scoped to their own sandbox |
| [SBX-009](#sbx-009) | Isolation is the safety mechanism, so there is no confirmation gate |
| [SBX-010](#sbx-010) | Result files live under `/home/user`, never `/tmp` |
| [SBX-011](#sbx-011) | The session is what gets reaped; the sandbox goes with it |
| [SBX-012](#sbx-012) | A call that cannot come out differently is not made twice |
| [SBX-013](#sbx-013) | A delegation's inline results are budgeted cumulatively |
| [SBX-014](#sbx-014) | The sub-agent trims what it re-sends |
| [SBX-015](#sbx-015) | A distributed plan step attaches to the conversation's sandbox; it never owns one |
| [SBX-016](#sbx-016) | The conversation's sandbox is reachable without a sub-agent |
| [SBX-017](#sbx-017) | Plugin code runs only from an immutable sandbox materialization |
| [SBX-018](#sbx-018) | Rendering a skill never provisions a sandbox |
| [SBX-019](#sbx-019) | Behavior shared with the outer loop lives in the wrapper, not the loop |
| [SBX-020](#sbx-020) | Caching a duplicate tool result was built, measured and reverted |
| [SBX-021](#sbx-021) | Bedrock runs the sandbox on AgentCore Runtime, through a protocol Seizu owns and an image it does not build |
| [SBX-022](#sbx-022) | The coding agent runs on Bedrock on a runtime of its own, through polled `exec` commands |
<!-- /decision-index -->

<a id="sbx-001"></a>

## SBX-001 — The backend is a small protocol, not an E2B client

**Applies to:** `reporting/services/sandbox_backend.py`

`SandboxBackend` is the five agent operations (`run_python`, `run_bash`,
`read_file`, `write_file`, `list_files`), `sandbox_id`, and three
remediation-only members (`run_bash_streaming`, `get_host`,
`get_traffic_access_token`). `_E2BSandboxBackend` alone knows E2B's shapes and
`BedrockSandboxBackend` alone knows AgentCore's (SBX-021). `open_backend`
dispatches on `SANDBOX_PROVIDER` and its signature is the lifecycle contract.
Output goes through the shared `python_output`/`bash_output`, so a model sees
the same text whichever provider runs. Account-wide operations (`kill_sandbox`,
`list_paused_sandboxes`) live here too and return the provider-agnostic
`SandboxSnapshot`.

**Why:** fixed tool names and output keep the inner agent's behaviour
provider-independent, and tests need no provider package.

**Don't:** widen the protocol for provider features; every member is something
each backend must implement or refuse. A `MagicMock` standing in for a backend
must have **every** member assigned explicitly — `@runtime_checkable` reads
members with `getattr_static`.

<a id="sbx-002"></a>

## SBX-002 — Oversized tool results are routed to a file by size, never by the model's choice

**Applies to:** `_invoke` in `reporting/services/mcp_builtins/sandbox.py`

A result over the byte or row bound is written to the sandbox and the agent
gets a receipt (`status: too_large_to_return`, path, row count, columns,
sample).

**Why:** when the agent chose via a `save_to_path` argument, it saved all 233
calls of a run (schema lookups included), read none back and re-queried, at 4.4×
the sandbox spend. By size, a file appears only where the alternative was a
truncated result. Triggering on bytes alone was worse: multi-thousand-row
results returned in full, and a turn went from 124 inner calls and a complete
answer to 880 calls and a 581-character answer with both steps failed.

**Don't:** re-expose the path as an argument, or drop the row bound.

<a id="sbx-003"></a>

## SBX-003 — The sub-agent is bound a narrow tool set, not the catalogue

**Applies to:** `_bound_tool_names` in `reporting/services/mcp_builtins/sandbox.py`

Bound = the read-only graph core (`SANDBOX_CORE_TOOLS`) ∪ what the conversation
disclosed (`chat_graph.current_disclosed_tools()`) ∪ what the delegating call
named in `tools`. Naming `tools` **only widens**: replacing the disclosed set
made a delegation under a skill that named one extra tool lose the skill's
tools and spend its budget rediscovering them.

**The core bypasses disclosure, not RBAC.** It is read per call and intersected
with the caller's permitted tools (no `query:execute`, no core). It defaults
non-empty because fetching data is what a sub-agent is for — the core covered
every delegation in four harness samples. Emptying it routes even Cypher
through a skill or an explicit `tools`.

**Why:** handing the sub-agent all 58 chat-safe tools re-sent ~3,800 tokens of
schema on every inner call (a fifth of a delegation's spend, two thirds of it
management CRUD); the bound set is ~830–1,100. It also leaked undisclosed tool
names into session memory, where the planner then required them. Harness, 4
samples before/after (with session memory and disclosure fixes): median sandbox
tokens 181k → 48k (non-overlapping), budget exhaustion 4/4 → 0/4, failed steps
4/5 → 0/8.

**Don't:** treat this as authorization (AGT-002) — `chat_safe_only` and
`exclude_confirmation_gated` bound `_invoke`. **Don't** diagnose a thrashing
sub-agent as a binding bug before checking the tools exist for that user: an
external proxy that 401s replaces its tools with `ext__<proxy>__seizu_authenticate`.

<a id="sbx-004"></a>

## SBX-004 — Discovery follows `CHAT_LLM_PROGRESSIVE_DISCLOSURE`

**Applies to:** `_discovery_tools`, `_skill_discovery_tools` in `sandbox.py`

| Setting | Discovery tools | `call_seizu_tool` may run |
|---|---|---|
| `false` | `find_seizu_tools`, `call_seizu_tool` | anything reachable |
| `true` (default) | `find_seizu_skills`, `load_seizu_skill`, `call_seizu_tool` | only what a loaded skill declared |

All routes share `_invoke`, so bounds, files and receipts are identical.

**Why:** free-text tool search under progressive disclosure is two disclosure
models in one system, and how an undisclosed name reached session memory
(SBX-003). A skill's `tools_required` names a workflow's tools and brings its
instructions.

**The cost:** with disclosure on, a tool no skill declares is unreachable on the
sub-agent's own initiative — on one deployment, skills covered 30 of 58 tools;
most of the rest were management CRUD or answerable by `graph__query`. The
delegating model naming `tools` is the intended route. **But this narrows
convenience, not reach:** with the default core, Cypher can do whatever the
gated read tools do. Real restriction is RBAC (`query:execute`) or an empty
`SANDBOX_CORE_TOOLS`.

**Don't:** add free-text search back under progressive disclosure, or bind
discovery tools when no skills exist. `load_seizu_skill` says explicitly when a
skill declares no tools.

<a id="sbx-005"></a>

## SBX-005 — One sandbox per conversation, suspended between turns

**Applies to:** `reporting/services/sandbox_session.py`

A `SandboxSession` is made ambient by `chat_agent_node` and `dispatcher_node`,
**per turn, not per step**; it opens lazily on the first delegation, suspends
at turn end (E2B `pause(keep_memory=True)`), and resumes next turn from
`ChatState.sandbox_id`.

**Why:** per-step sessions hid sibling steps' files (`asyncio.gather` copies the
context, not the object), and destroying at turn end made the next turn
re-fetch everything.

**Memory is kept, a deliberate security trade:** untrusted processes survive
into the next turn, bounded to one user's thread, still network-isolated and
credential-free. Filesystem-only suspension **does not work** on E2B: the code
interpreter is a process, so every resume came back with port 49999 closed and
`run_python` failing 502, and five manual restarts of the service all failed. It
shipped broken and survived four harness runs because the agent silently worked
around the dead interpreter. The way out is persisting files and cold-booting,
which is how Bedrock works (SBX-021).

**Don't:** "tidy" E2B to `keep_memory=False` (a test pins it). **Don't** assume
the lifecycle bounds retention: `SANDBOX_SESSION_TIMEOUT_SECONDS` bounds a
*running* sandbox, and an abandoned thread's sandbox is reclaimed only by the
SBX-011 sweep.

<a id="sbx-006"></a>

## SBX-006 — Only terminal resume failures create a replacement sandbox

**Applies to:** `open_backend`, `_terminal_resume_errors` in `sandbox_backend.py`

A failed resume creates a fresh sandbox **only** for terminal errors
(`SandboxNotFoundException`, `NotFoundException`); timeouts, rate limits and
auth failures propagate.

**Why:** replacing on a transient error leaves the old sandbox paused and
billed while its id is overwritten. A changed `sandbox_id` is how callers learn
the old files are gone, so it must mean they are.

**`sandbox_id` is written whenever a sandbox was opened, empty string
included** (`SandboxTeardown(opened, suspended_id)`): the reducer overwrites, so
omitting the key left a dead id in the checkpoint, later turns retried a dead
resume, and the digest advertised receipts for it. A turn that opened nothing
leaves the id alone. Test persisted checkpoint state, not the close call's
return value — the tests that existed while this was broken asserted a return
that was already right.

<a id="sbx-007"></a>

## SBX-007 — Error paths abandon the session; they do not destroy it

**Applies to:** `abandon_sandbox_session()` in `sandbox_session.py`

On a failed turn, a **resumed** sandbox is kept and a freshly **created** one is
destroyed.

**Why:** a resumed sandbox's id is already checkpointed, and destroying it would
cost a long conversation all its work over one broken turn. A sandbox created by
the failing turn has its id nowhere, so pausing it would strand it.

**Don't:** collapse this into a single "always pause" or "always kill" path.

<a id="sbx-008"></a>

## SBX-008 — Session memory carries receipts, scoped to their own sandbox

**Applies to:** `reporting/services/episodic_memory.py`

`EpisodeLog` is per step; `SessionLedger` carries episodes and **receipts**
(files an oversized result was written to, with the task as their purpose)
across turns. Receipts render **only for their own `sandbox_id`**. Sub-agents get
`EpisodeLog.recall(sandbox_id=...)`, built after the backend resolves; the
top-level agent gets the shorter `session_digest()`. Both are fenced as
untrusted.

**Why:** without a record of the file the next turn re-runs the query (the cost
SBX-002 avoids); scoping by sandbox id stops a replacement sandbox advertising
files that no longer exist.

<a id="sbx-009"></a>

## SBX-009 — Isolation is the safety mechanism, so there is no confirmation gate

**Applies to:** the `sandbox__delegate` registration in `sandbox.py`

`chat_safe_without_confirmation=True` and `chat_only=True`.

**Why:** the sandbox is network-isolated from Seizu's stores and holds no
credentials (on Bedrock, a role that can do nothing useful — SBX-021), so there
is nothing to approve; `chat_only` keeps it off the MCP endpoint.
Confirmation-gated tools are excluded from the sub-agent, which runs inside one
outer tool call and cannot do the confirmation round trip. Persistence
(SBX-005) deliberately lets untrusted output live for a conversation, bounded
to one user's namespaced thread.

**Don't:** grant the sub-agent a confirmation-gated tool because the runtime
would catch it; that is a backstop, not the control.

<a id="sbx-010"></a>

## SBX-010 — Result files live under `/home/user`, never `/tmp`

**Applies to:** `_RESULT_DIR` in `reporting/services/mcp_builtins/sandbox.py`

A file under `/tmp` is gone after pause/resume; under `/home/user` it survives.
With `_RESULT_DIR=/tmp/seizu_results`, every oversized result vanished at the
turn boundary while the ledger kept advertising it
(`not found: lstat /tmp/seizu_results`).

**Don't:** put anything meant to outlive a turn under `/tmp`, or rely on
`keep_memory=True` to save it — cold-boot providers would reintroduce the bug.

<a id="sbx-011"></a>

## SBX-011 — The session is what gets reaped; the sandbox goes with it

**Applies to:** `reporting/services/session_reaper.py`,
`reporting/services/session_reaper_schedule.py`,
`reporting/temporal_workflows/session_reap.py`, the account-wide helpers in
`sandbox_backend.py`

Nothing deleted an abandoned thread, and nothing bounded a paused sandbox: one
developer account held 59 suspended sandboxes, all abandoned threads.

**The session is the unit.** Reaping sandboxes by their own age would silently
empty live conversations, so the sweep retires *sessions* idle past
`CHAT_SESSION_REAP_IDLE_SECONDS` (measured from `updated_at` in Seizu's store,
never the provider's timestamps) through the same `delete_thread_state` as a
user's delete. **This deletes chat history**, so `CHAT_SESSION_REAP_ENABLED`
defaults to false — an upgrade must not quietly start deleting transcripts. Set
the window before enabling: the first sweep collects everything past it. `0`
means off, not "immediately".

**Two passes:** idle sessions (from the store; session, checkpoint and sandbox),
and orphan sandboxes (from the provider's paused listing; sandboxes with no
session — a failed kill, a run that died before its record, a restored
database). An orphan must be older than `SANDBOX_SESSION_TIMEOUT_SECONDS`, since
a session record can lag its sandbox. On Bedrock the orphan pass reads S3
markers, and does not exist with session storage (SBX-021).

- **Ownership is per deployment:** only an exact `SEIZU_DEPLOYMENT_ID` match on `seizu_managed` is reapable, filtered provider-side, so production and staging on one account never reap each other. Set the id whenever credentials are shared.
- **A Temporal Schedule is the singleton** (fixed id, `SKIP` overlap, reconciled idempotently by every replica). A deployment without a worker does not reap; use `SANDBOX_SESSION_PERSIST=false` there.
- **A returning user wins, by one conditional write.** `claim_chat_session_for_retirement` sets `retiring_at` conditioned on the listed `updated_at`, and a turn's admission writes conditioned on `retiring_at` being unset (AGT-008). Exactly one commits; a re-read before an unconditional delete only narrows the window. Sandboxes get only a paused-state re-check before the kill — losing one costs cached files, not a conversation.
- **The session record is deleted last**, as its own tombstone: a partial sweep leaves a claimed idle session the next sweep re-claims (claims condition only on `updated_at`, so they can be retaken) and finishes.
- **Bounded indexed query:** at most `_MAX_SESSIONS_PER_PASS`, oldest first, through the `(origin, updated_at)` index (migration `0006`).
- **Gated on its own settings only**, not `CHAT_ENABLED` or `SANDBOX_ENABLED` — turning a feature off doesn't free what it created, and the worker once read chat as disabled from a missing env var and deleted its own schedule.
- **Checkpoints accumulate until retirement**, bounded per checkpoint by `CHAT_MAX_PERSISTED_MESSAGES`. If that needs paying down, prune *superseded* checkpoints; never expire the current one apart from its session.

**Don't:** reap a sandbox whose session is alive, or untagged/foreign-tagged
sandboxes by default; move the sweep into a worker-local loop; delete the
session record before its checkpoint; or let a schedule failure escape worker
startup.

<a id="sbx-012"></a>

## SBX-012 — A call that cannot come out differently is not made twice

**Applies to:** `_invoke`, `_drop_unset_arguments`, `_unchanging_outcome`,
`_repeat_note`, `_file_result_receipt` in
`reporting/services/mcp_builtins/sandbox.py`

Observed: a sub-agent re-issuing one call until its step's budget (718k tokens)
was gone, invisible in the answer.

- **Unset arguments are dropped, not sent as null.** The args model defaults optionals to `None`, and GitHub rejects `parameter sort is not of type string, is <nil>` every time. Only `None` is dropped; `0`, `False` and `""` are values.
- **An identical repeat of a settled call is answered from its result** — a refusal on grounds that won't change, or an authoritative empty result — with a note saying why repeating can't help. Transient markers (429, 5xx, rate limit, timeout, unavailable, connection) always run again: treating every error as settled lost two searches a 429 had only deferred. Anything ambiguous runs again.
- **A receipt describes shape, not data:** the key rows live under (`rows_at`, plus the access path in `next_step`), then per column its types (unioned across sampled rows) and a bounded example showing format (`"high"` not `"HIGH"`, ISO timestamp not epoch). 31% smaller than two sample rows on a 15-column row, and complete. The sub-agent had been guessing `d.get("results") or d.get("rows")`. Non-object rows keep a sample.
- **Documents get a bounded head** (`SANDBOX_PREVIEW_MAX_BYTES`, as `preview_file`), not a bare path that costs a `run_python` to inspect.

<a id="sbx-013"></a>

## SBX-013 — A delegation's inline results are budgeted cumulatively

**Applies to:** `_invoke` in `reporting/services/mcp_builtins/sandbox.py`,
`SANDBOX_INLINE_RESULT_BUDGET_TOKENS`

A result goes to a file if it exceeds `CHAT_TOOL_RESULT_MAX_ROWS`, then
`SANDBOX_MAX_OUTPUT_BYTES`, then a **cumulative**
`SANDBOX_INLINE_RESULT_BUDGET_TOKENS` (60,000) across everything the delegation
already returned inline. `0` keeps only the per-call triggers.

**Why:** per-call triggers catch one big row set, not many small ones: 90 GitHub
calls of a few KB each put 1.1M tokens through one sub-agent and wrote one
receipt. **Tokens, not bytes**, because the window is what's protected and
bytes per token swings ~2× between prose and dense JSON; `count_tokens` uses the
cached chars-per-token fallback, and bytes stay the outer cap. Only safe once
receipts described their contents ([SBX-012](#sbx-012)).

<a id="sbx-014"></a>

## SBX-014 — The sub-agent trims what it re-sends

**Applies to:** the `pre_model_hook` on `create_react_agent` in `_delegate`

The inner loop bounds its input with `_trim_inner_loop_messages`, as the
single-agent path and worker do, sized by `chat_context.history_token_budget`,
returned as `llm_input_messages` so graph state and the final answer are
untouched. Shed exchanges become a deterministic digest, so a shed result isn't
fetched again.

**Why:** it was the only untrimmed loop, so cost grew with the square of the
work: **20 calls, 1,500,173 tokens** on one step, none of it repetition. SBX-013
limits what arrives; this limits what is re-sent, the larger effect.

**The same hook carries the live budget note** (`_live_budget_note`), re-read
before every call and placed last (it changes every call, and anything after it
would lose the cached prefix). A note composed once at start never told a long
delegation it had crossed its share.

<a id="sbx-015"></a>

## SBX-015 — A distributed plan step attaches to the conversation's sandbox; it never owns one

**Applies to:** `sandbox_session.attach_sandbox_session`,
`SandboxSession(attach=True)`, `open_backend(create_if_missing=, detach_on_exit=)`,
`chat_orchestrator._shared_sandbox_id`

A step running as its own activity (AGT-018) **attaches**: it connects by id and
on exit neither pauses nor kills (`detach_on_exit`). The coordinating turn alone
opens, suspends and writes `ChatState.sandbox_id`, and opens the sandbox
**eagerly** before a distributed batch, since a worker can't and any step may
delegate. A failure to open does not fail the batch.

**An attaching session never creates one** (`create_if_missing=False`): a step
that quietly created its own would leave a sandbox nobody holds the id for —
never suspended, never reaped, its files invisible to siblings and the next
turn. A step that can't attach runs without a sandbox.

**Don't:** give each step its own sandbox and copy artifacts: N sandboxes, steps
blind to siblings, and the conversation's files out of reach.

<a id="sbx-016"></a>

## SBX-016 — The conversation's sandbox is reachable without a sub-agent

**Applies to:** `sandbox.py::_direct_tools`, `_direct_backend`,
`_handle_write_file` / `_handle_read_file` / `_handle_list_files` /
`_handle_run_python`; `SANDBOX_DIRECT_TOOLS_ENABLED`

The chat agent gets `sandbox__write_file`, `read_file`, `list_files` and
`run_python` directly; shell work stays delegation-only (exploration is what
delegation is for).

**Why:** one turn spent 569s across 43 sub-agent calls (13.2s each) where the
sandbox operations themselves took 739ms. These grant nothing delegation
doesn't, so they share its permission, confirmation reasoning (SBX-009) and
`chat_only`.

- **A write records a receipt**, so files primed now are advertised to later delegations (SBX-008).
- **No private-sandbox fallback**: `_direct_backend` returns a reason rather than open a sandbox nobody holds the id of, and an attaching step can't open one (SBX-015).
- **The cost is schema** on every outer call (they are always disclosed, or they would be missing when wanted). `SANDBOX_DIRECT_TOOLS_ENABLED` turns them off without disabling delegation. Choosing between direct and delegated work is the model's call.

<a id="sbx-017"></a>

## SBX-017 — Plugin code runs only from an immutable sandbox materialization

**Applies to:** `materialize_plugin_skill`, `sandbox__run_script`

A skill is materialized under `/home/user/seizu_plugins` at a path containing
its revision and package digest, digest marker written last. Scripts run there
as an argv-array subprocess inside the sandbox; web and worker processes never
execute package code.

**Why:** package scripts are untrusted; the conversation sandbox keeps
SBX-009's boundary and makes the skill's files available, and revision-addressed
paths stop a later publish changing code mid-turn.

<a id="sbx-018"></a>

## SBX-018 — Rendering a skill never provisions a sandbox

**Applies to:** `mcp_runtime._get_prompt_core`, `materialize_plugin_skill`

A render attaches and materializes package files only when the skill ships
`scripts/` **and** the caller holds `sandbox:delegate`, opening the
conversation's sandbox if needed.

**Why:** the ambient session opens lazily, so materializing on every render let
a user without `sandbox:delegate` provision a billable sandbox by loading a
skill. A third condition — only if already open — was tried and reverted: the
sandbox opens *after* the render, so `verify_packaged_assets` addressed files
never written (caught live, not by tests).

**Don't:** materialize for a skill without scripts or a caller without
`sandbox:delegate`.

<a id="sbx-019"></a>

## SBX-019 — Behavior shared with the outer loop lives in the wrapper, not the loop

**Applies to:** `_ToolMessageNormalizingModel` in `sandbox.py`,
`chat_graph._run_llm_tool_turn`; `budgeted_context_max_tokens`,
`detect_tool_markup`, `tool_markup_retry_message`, `tool_markup_fallback`

The sub-agent runs `create_react_agent`, not `_run_llm_tool_turn`, so it
inherits what lives in the model wrapper (`_ToolMessageNormalizingModel.ainvoke`:
reservation, scoping, tracing, cache breakpoints) and misses what lives in the
loop. Shared behavior goes in the wrapper; where it must live in the loop, it is
exported and called from both, with decisions passed in (`degraded=`) rather
than read from global state.

**Why:** three loop features were never ported, each silently: tool-markup
detection (markup written as prose came back as findings, into the episode log
the next sub-agent trusts); context-overflow retry (reported as "Sandbox task
failed"); and budget-aware context sizing, in the loop that spent 200,761 of a
turn's 246,210 tokens. The same split left `_get_sandbox_model` bypassing
`chat_models.resolve` (AGT-043).

**Don't:** re-implement outer-loop behavior in `sandbox.py`; a second copy
drifts.

<a id="sbx-020"></a>

## SBX-020 — Caching a duplicate tool result was built, measured and reverted

**Applies to:** anyone proposing to dedupe sub-agent tool calls across parallel
plan steps. Related: AGT-027, SBX-015.

Identical calls do recur across plan steps (up to 13 of 97), which `_settled`
(per delegation) cannot catch. A content-addressed cache under
`/home/user/seizu_cache` (`sha256(tool + canonical arguments)`, TTL, behind a
flag) hit **10.9%** of lookups and showed no benefit ($0.171 baseline vs $0.281
armed, n=2 each on a noisy box).

**Why it cannot pay, which generalizes:** a duplicate costs a fetch *and* a model
call, and a cache removes only the fetch — `get_file_contents` averaged 1.16s
against ~7s per sub-agent model call, and cached text costs the same tokens. It
also added a `read_file` per lookup. Persisting a delegation's own result had
already removed most duplicates.

**Don't:** cache tool results to cut duplicate work. The lever that would pay
removes the model call: making `_settled`'s stuck notice survive across
delegations — carefully, since the per-delegation reset is deliberate.

<a id="sbx-021"></a>

## SBX-021 — Bedrock runs the sandbox on AgentCore Runtime, through a protocol Seizu owns and an image it does not build

**Applies to:** `reporting/services/sandbox_bedrock.py`,
`reporting/services/sandbox_bedrock_runtime.py`,
`reporting/services/sandbox_protocol.py`,
`docs/root/dev/sandbox-image-protocol.md`,
`scripts/sandbox_image_conformance.py`

- **Runtime, not Code Interpreter.** Code Interpreter can't resume a stopped session, has no managed storage, and its only persistence is a VPC mount shared by every session. Runtime's storage is per `runtimeSessionId` and survives `StopRuntimeSession` — SBX-005's "persist files and cold-boot", from the provider.
- **A protocol, not the command API.** `InvokeAgentRuntimeCommand` logs every command's text (code, file contents, graph results) to CloudWatch, caps commands at 64 KB (SBX-002 files are 10 MB), and loses interpreter state between commands. `seizu-sandbox/1` is one JSON request per operation over `POST /invocations` (≤100 MB) with a persistent interpreter. Seizu owns the contract (models, JSON Schema, spec, conformance checker); the image lives in its own repository.
- **`/home/user` is symlinked onto `/mnt/workspace`**, so every path Seizu writes (SBX-010, SBX-017) lands in the mount.
- **A marker detects lost storage.** Session storage is erased silently after 14 idle days and by **every** runtime update, and the id stays valid. `hello` writes `$HOME/.seizu-sandbox` at creation and checks it on resume; a missing marker is SBX-006's terminal case. A foreign id (an E2B id after switching) is treated the same, without calling AgentCore.
- **Kill means stop, then delete.** Neither storage mode deletes provider-side. The stop must succeed first, since running processes recreate objects after listing (a review reproduced it): session storage is stopped, wiped in a fresh microVM, stopped again; S3 is deleted key by key (`DeleteObjects` reports per-key failures in its response), re-listed until empty, marker last, so a partial delete stays findable by the orphan sweep.
- **Retries never run code twice.** SDK retries are off (with them, a lost response re-ran `run_python`). `_with_retries` retries throttling, a starting session's 409 and an unopened connection for any operation; server errors, timeouts and drops only for idempotent ones (reads, whole-file writes, `hello`, `wipe`).
- **Code runs on its own thread pool**: blocking calls outlive cancellation, and on the shared executor they starved `StopRuntimeSession`.
- **Two storage modes.** `session`: no bucket, 1 GB, preview, erased by updates. `s3` (`<prefix>/{runtimeSessionId}/`): survives updates, listable (the orphan pass works) and deletable without booting; object semantics (no append, rename or symlink) are told to the agents. The sandbox's role reaches the bucket and its credentials are readable in the VM, so the role is scoped with `aws:AgentCoreRuntimeSourceSid`; verified live (2026-11-27) that one session could read only its own prefix.
- **The role replaces "holds no credentials"** (SBX-009): AgentCore serves it to any code in the VM, so it allows only ECR pull and logs. Seizu refuses a PUBLIC-mode runtime unless `SANDBOX_ALLOW_INTERNET` intends it, and refuses per-sandbox internet requests.
- **Provisioning without a lock.** The Temporal worker reconciles the runtime at startup, alongside the worker; replicas race, so Create/Update carry a `clientToken` hashed from config and the replaced version. Nothing updates unless a managed field differs, since an update empties session storage. Web processes only look the runtime up and cache it once READY.
- **An operator's runtime is checked, not trusted** (`SANDBOX_BEDROCK_MANAGE_RUNTIME=false`, for least privilege and endpoint-based rollout). Kill and the sweep depend on the version's mount, so `check_operator_runtime` refuses sandboxes unless the version `SANDBOX_BEDROCK_QUALIFIER` serves mounts that workspace, speaks HTTP and has no unaccepted internet access, re-checked every five minutes (a failed AWS call keeps the last good answer). An unset MMDSv2 setting only warns: as of `hashicorp/aws` 6.74.0 and `awscc` 1.111.0 Terraform cannot set it, nor an S3 mount, so Terraform users get `session` storage.

**Don't:** switch to the command API to drop the image (CloudWatch logging is
the reason); update the runtime on every startup to "make sure" (it erases every
conversation's files); or drop the marker check because resumes usually work.

<a id="sbx-022"></a>

## SBX-022 — The coding agent runs on Bedrock on a runtime of its own, through polled `exec` commands

**Applies to:** `reporting/services/sandbox_bedrock.py` (`RuntimeSpec`,
`BedrockSandboxBackend.run_bash_streaming`),
`reporting/services/sandbox_bedrock_runtime.py`,
`reporting/services/sandbox_protocol.py` (`exec_*`, `EXEC_CAPABILITY`),
`reporting/services/sandbox_agent.py` (`SANDBOX_AGENT_MODEL_PROVIDER`),
`reporting/services/sandbox_remediation.py`

With the agent on Bedrock (`SANDBOX_AGENT_SANDBOX_PROVIDER`, default
`SANDBOX_PROVIDER`), both remediation sandboxes are sessions of a **second**
runtime (`SANDBOX_AGENT_BEDROCK_*`): internet access, no storage, and an image
listing the `exec` capability. A phase is `exec_start`, long-polled `exec_read`
by offset, then `exec_kill`. `SANDBOX_AGENT_MODEL_PROVIDER=bedrock` calls models
with the runtime role or a Bedrock API key, and refuses the credential proxy.

- **Its own runtime:** the agent needs internet, `bedrock:InvokeModel` and git/gh/node — all runtime-level (SBX-021), and none of which a chat sandbox holding graph results may have. A configuration naming one runtime for both is refused.
- **No storage:** nothing in a run is worth keeping, a clone exceeds 1 GB of session storage, and S3 semantics break git's rename locks. A leaked session leaves nothing once stopped. Session lifetime derives from `REMEDIATION_TIMEOUT_SECONDS`.
- **Polling, not one invocation:** a synchronous invoke is capped at 15 minutes and a phase can run 30; a held stream makes a dropped connection leave the command's state unknown. Seizu chooses the command id, so every call is retryable without running code twice. The 20s wait keeps quiet commands cheap; `/ping` reports busy so the idle timeout can't stop a running command.
- **Env travels per request** (WF-005's per-command isolation: the GitHub token never reaches the agent). AgentCore doesn't log invocation payloads; the image must neither log nor retain the env, and conformance tests it.
- **No proxy:** Bedrock credentials are already short-lived (metadata-service role, or a minted key via `SANDBOX_AGENT_API_KEY_COMMAND`), and AgentCore can't connect one sandbox to another's port. The cost: nothing caps spend in-run, so the role must allow `InvokeModel` only on the agent's models, with account quotas as backstop.
- **Codex's model names its provider** (`amazon-bedrock-runtime` vs `amazon-bedrock` use different endpoints and ids), as a prefix on `SANDBOX_AGENT_MODEL`; Seizu writes `~/.codex/config.toml` (no credential) to the agent sandbox, since Codex reads neither from env.
- **Isolation unchanged:** the push sandbox is a fresh microVM that never ran the agent, and the role grants nothing on GitHub.
- **Verified for Claude Code only** (metadata-service credentials under MMDSv2, live `make remediation_smoke SMOKE_MODEL=1`, 2026-12-07). Codex reached Bedrock but the account lacked the model; opencode is untested live. For an unconfirmed CLI, a minted API key avoids depending on the metadata service.

**Don't:** run the agent on the chat runtime or give that runtime
`InvokeModel`; mount storage on the agent's runtime (nothing deletes it); or run
a phase through `run_bash` (one invocation bounds it, and it has no per-command
env).
