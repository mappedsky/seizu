# Chat agent: tools, confirmation and elicitation (`AGT`)

What the chat agent may call, which calls need a person's confirmation, and how
a call that needs input parks and resumes. Part of the
[chat agent log](../chat-agent.md); IDs are shared across its files.

Primary code: `reporting/services/mcp_runtime.py`,
`reporting/services/mcp_builtins/`, `reporting/services/mcp_server.py`,
`reporting/services/chat_graph.py`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [AGT-001](#agt-001) | Chat tools fail closed |
| [AGT-002](#agt-002) | Progressive disclosure is a context economy, not an authorization boundary |
| [AGT-005](#agt-005) | Report configs are validated at save time |
| [AGT-031](#agt-031) | A sub-agent's tool signature is the tool's schema, composite types included |
| [AGT-050](#agt-050) | MCP forms decide existing action confirmations |
| [AGT-051](#agt-051) | Confirmation elicitation mode is an operator's choice, defaulting to URL |
| [AGT-052](#agt-052) | Modern URL elicitation has a Codex compatibility gap |
| [AGT-054](#agt-054) | Denial recovery has action and session bounds |
| [AGT-055](#agt-055) | External input parks a call and resumes through an owner action |
| [AGT-056](#agt-056) | Human-input resumes share dispatch, not approval semantics |
| [AGT-057](#agt-057) | An elicitation resume offers the finish tool, and never answers with nothing |
<!-- /decision-index -->

<a id="agt-001"></a>

## AGT-001 — Chat tools fail closed

**Applies to:** `mcp_runtime.list_tools_for_user(chat_safe_only=True)`

Chat sees only built-ins whose `required_permissions` are all in
`_CHAT_SAFE_PERMISSIONS` (read/inspection only), plus mutating built-ins that
carry an action-confirmation resolver.

**Why:** a new write or delete tool is hidden from chat until deliberately
exposed. Exposing by default fails silently.

**The exceptions are documented at the tool registration**, and there are two:

- `reports__create` — creates a new *private* report and modifies nothing existing. It carries a **conditional** resolver for the one case where it publishes (filing into a space).
- `sandbox__delegate` — isolation is the control (SBX-009).

`reports__clone` is gated **unconditionally**: whether it publishes depends on
the source's placement, which is the resolver's job to read, not the handler's.

**Don't:** add a third exception without recording it here and at the
registration.

<a id="agt-002"></a>

## AGT-002 — Progressive disclosure is a context economy, not an authorization boundary

**Applies to:** `CHAT_LLM_PROGRESSIVE_DISCLOSURE`, `chat_orchestrator._required_action_spec`

RBAC is the boundary: `chat_safe_only` + `chat:tools:call` bound
`_list_chat_tools` and everything a sandbox sub-agent could reach. What a model
is *shown* — and, under progressive disclosure, what a sub-agent may call
without loading a skill (SBX-004) — is narrower, and decides what is convenient,
never what is permitted. Therefore:

- `ChatState.disclosed_tools` carries across turns, and the planner's capability context includes what earlier turns unlocked.
- A tool a plan names in `required_action` is **disclosed rather than refused**; `_required_action_spec` resolves against the full permitted set, and only a tool that does not exist *for that user* is an error. `suggested_tools` still come from the disclosed pool.

**Why:** refusing cost real work for no security gain. The planner reads session
memory, which names tools earlier turns (and sub-agents) used; steps were
blocked on `Required tool action cve_analysis__get_recent_cves is not available`
for a tool the previous turn had just used.

<a id="agt-005"></a>

## AGT-005 — Report configs are validated at save time

**Applies to:** `CreateVersionRequest.validate_report_config`

Configs are validated against the `Report` schema when saved, and markdown
panels must carry content in `markdown`.

**Why:** otherwise an agent stores a config that renders empty and gets no
signal. An actionable error at save time turns a broken report into a retry.

<a id="agt-031"></a>

## AGT-031 — A sub-agent's tool signature is the tool's schema, composite types included

**Applies to:** `mcp_builtins/sandbox.py::_py_type_for`, `_JSON_SCALAR_TO_PY`,
`_build_seizu_tools`

A sub-agent's tools are pydantic models built from each tool's JSON Schema.
`array` maps to `list[<item type>]` (`list[str]` when the items are unstated)
and `object` to `dict[str, Any]`; only a genuinely unknown type falls back to
`str`.

**Why:** the fallback once caught arrays, so the sub-agent was told array
parameters were strings, passed strings, and failed with
`could not be coerced to []string`. On one turn that was **12 of 12 tool
errors**. The sub-agent absorbed each failure as an ordinary result, so it was
invisible until tool spans (AGT-029) existed.

<a id="agt-050"></a>

## AGT-050 — MCP forms decide existing action confirmations

**Applies to:** `mcp_server._handle_call_tool`, `mcp_runtime._ensure_tool_confirmation`

An MCP 2026-07-28 client advertising form elicitation gets an
`InputRequiredResult` for a pending Seizu approval, keyed by the confirmation
ID. The runtime revalidates permissions and arguments, then resolves the
existing confirmation record (caller/session/tool/target/argument-hash scope).
The form has no fields: accept approves, decline denies, cancel leaves it
pending. Execution still consumes the ordinary atomic grant. Other clients keep
the browser URL flow.

**Why:** an approval needs a decision, not credentials, so a client form saves
a browser round trip, and the modern input-required flow works on stateless
HTTP (legacy callbacks need a back-channel we don't keep). Reusing the record
keeps ownership, expiry, attribution and the execution claim. A required
`confirm` checkbox was removed: it restated accept/decline, and a client that
submitted without toggling it silently denied and held the denial. The SDK's
capability check cannot tell form from URL support, so the transport reads the
per-request mode declaration itself.

**Don't:** turn a form response into a permission grant or bypass flag, or
replace upstream account authorization by URL (AGT-059) with a form.

<a id="agt-051"></a>

## AGT-051 — Confirmation elicitation mode is an operator's choice, defaulting to URL

**Applies to:** `mcp_server._elicitation_mode`, `_elicitation_params`,
`settings.MCP_CONFIRMATION_ELICITATION_MODE`

`url` (default) sends the client to Seizu's confirmation page; `form` uses
AGT-050; `permission` picks `form` for holders of `chat:bypass_permissions` and
`url` for everyone else; `off` returns the payload as content. In `url` mode the
client's response never decides — the responder re-reads the record. A client
that cannot do the configured mode gets content, never the other mode. Only a
first attempt elicits; an unapproved continuation gets the payload.

**Why:** nothing shows a person saw a form. A client that auto-answers approves
everything its caller may do, undetectably. Deciding in Seizu removes the client
from the trust path; `permission` reuses the deployment's judgement about who
may skip confirmations. Falling back from `url` to `form` would let any client
opt into the weaker flow. A bare `elicitation: {}` counts as form support only:
Claude Code 2.1.263 advertises it and then rejects URL requests outright.

**Don't:** let a `url`-mode response decide a record, or downgrade the mode for
a missing client capability.

<a id="agt-052"></a>

## AGT-052 — Modern URL elicitation has a Codex compatibility gap

**Applies to:** `mcp_server._elicitation_params`

Keep the SDK's protocol-version serialization for URL elicitation. Codex
0.153.4's modern URL path is not compatible with Seizu: it requires
`elicitationId`, which the SDK strips at MCP 2026-07-28 (setting it on the
request object does not reach the wire), and fails with `Unexpected response
type`. The confirmation stays pending and the report intact. Codex advertises
URL support, so it is offered URL mode.

**Don't:** downgrade to form elicitation to work around a URL-client failure.

<a id="agt-054"></a>

## AGT-054 — Denial recovery has action and session bounds

**Applies to:** `action_confirmations`, `report_store.sql`, `ConfirmationPage`

An identical action gets one extra prompt after a denial (default). Five live
denials for the user, source and session refuse further prompts with
`confirmation_denial_limit`. Both are configurable; the window is the existing
record expiry. Counts are SQL aggregates over unexpired denied rows. Approved
grants stay consumable and outstanding confirmations can still be decided — this
is a denial budget, not a concurrency cap. Only the owner decision route can
reverse denied → approved (expiry- and status-conditional update); a reversed
denial stops counting. MCP form continuations never reverse or re-prompt after a
decline. The budget refusal is its own MCP error and chat block reason.

**Why:** fingerprint stickiness (#314) locked out honest identical retries while
changing one argument gave unlimited prompts. One extra prompt recovers a
mis-click; the session budget survives argument variation; five leaves room for
several distinct actions; owner reversal recovers past either budget without a
model-driven prompt. Backoff would add state without bounding a patient caller.

<a id="agt-055"></a>

## AGT-055 — External input parks a call and resumes through an owner action

**Applies to:** `chat_elicitations`, `external_mcp`, chat resume commands,
orchestrated step results, `ChatElicitationCard`

An interactive MCP 2026-07-28 input request is stored as a bounded group, ends
the turn, and resumes with the original arguments and opaque continuation state
once the owner answers. Legacy callbacks are cancelled. Form capability is
advertised only on opted-in interactive top-level or orchestrated calls;
discovery, detached runs and sandbox sub-agents never get it. URL capability
stays available for AGT-059 recovery. Sampling and roots are unsupported.

**Why:** a Temporal activity has no inbound channel (AGT-008), and a legacy
callback needs a live upstream session. A modern continuation survives the
activity ending and a reload without holding a worker, and reusing the
confirmation pause lets the coordinator resume a parked call without rerunning
the remote step's model loop.

- **Values are input, not secrets.** Responses are owner-scoped and forwarded through `input_responses`; upstream results may echo them into history and model context. Forms warn against entering credentials, which belong in URL elicitation. Redaction was removed: substring matching corrupted results and no heuristic could guarantee confidentiality.
- **Schemas are not trusted UI.** Forms are a bounded flat primitive subset rendered as escaped text; URLs keep the operator-pinned origin and are revalidated before display, whatever the opt-ins.
- **Replay is not authorization.** It re-checks permissions, discovery and confirmation policy, consumes the group once, and links any approval needed during resume to the continuation. Declined, cancelled and expired requests are terminal. Resumed reads are verified but never retried, since the call may already have had effects. Detached runs still never replay.
- **A sandbox delegation that elicits** records the request and returns; a later delegation may consume the continuation for the exact tool, arguments, owner, thread and proxy. Sandbox files and receipts survive; the earlier model loop does not (SBX-005, SBX-008) — keeping it would be a second continuation lifecycle.
- **The UI shows the recorded outcome**, not consumption, which does not prove the upstream call succeeded. The outcome is folded into the parked entry (appending replayed the wait beside its answer on every reload). An answered card closes on dispatch, not on the delivery promise, which settles with the turn. Dismissal is view-local, so an unclaimed card returns on reload.

<a id="agt-056"></a>

## AGT-056 — Human-input resumes share dispatch, not approval semantics

**Applies to:** `useChatHumanInputResume`, `ChatInterface`

Approval decisions, external-input responses and approval recovery links share
one browser dispatcher for hidden, ID-only continuation messages. It checks the
originating conversation is the current one and sends exactly one
kind-specific resume field. Decisions and values stay in their own owner-scoped
APIs, with separate pending-group, cancellation and execution-claim rules.

**Why:** the separate send paths had already diverged (approval touched the
session and carried a mutable fallback ID; elicitation did neither), and an
answer finishing after navigation could resume into another thread. Looping
back through Seizu's own MCP endpoint would add transport and identity handling
around an already shared runtime (AGT-050).

**Don't:** put response values in the hidden message, use MCP loopback for
first-party approvals, or let a generic resume bypass either kind's checks —
answering a form supplies input, not an action grant.

<a id="agt-057"></a>

## AGT-057 — An elicitation resume offers the finish tool, and never answers with nothing

**Applies to:** `chat_graph._resume_elicited_tool_turn`

The turn summarizing an answered input request is offered `respond_to_user` and
reads its answer from that call, then the message content, then — if both are
empty — the tool result itself.

**Why:** the system prompt requires a post-action answer through
`respond_to_user`, but this turn ran with no tools, so a model that obeyed had
its call dropped and persisted an empty message. History drops empty messages,
so the answer vanished on reload and the parked detail reverted to awaiting
(AGT-055) — intermittently, whenever the model chose the tool over prose.

**Don't:** run a post-action turn without the terminal tool its prompt demands,
or let any resume path persist an empty answer.
