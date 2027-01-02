# Chat agent decisions (`AGT`)

Decisions about what the chat agent may do, what it is shown, and how a turn is
driven. Cost and context shaping live in [chat context](chat-context.md);
sandbox delegation in [sandbox](sandbox.md). Entries are grouped by topic below;
each is its own page at `agt/agt-NNN.md`.

## Turns and runs

How a chat turn is admitted, delivered and stored, and how unattended runs
(headless, scheduled, the query console's generator) differ from it.

Primary code: `reporting/services/chat_turns.py`,
`reporting/temporal_workflows/chat_turn.py`, `reporting/routes/chat.py`,
`reporting/services/headless_chat.py`, `reporting/services/agent_run.py`,
`reporting/services/chat_messages.py`, `src/api/chatTransport.ts`.

<!-- decision-index:agt -->
| ID | Decision |
|----|----------|
| [AGT-003](agt/agt-003.md) | Message tags exclude messages from context without deleting them |
| [AGT-004](agt/agt-004.md) | Thread ids are namespaced server-side |
| [AGT-006](agt/agt-006.md) | Headless runs execute as the schedule's creator, with permission-based bypass |
| [AGT-007](agt/agt-007.md) | Scheduled chats run on Temporal, and their sessions are not chat sessions |
| [AGT-008](agt/agt-008.md) | An interactive turn is detached from the connection watching it |
| [AGT-044](agt/agt-044.md) | Thinking is streamed as a detail, and filed by the phase that produced it |
| [AGT-058](agt/agt-058.md) | Console query generation is one model call, not a headless chat turn |
| [AGT-066](agt/agt-066.md) | A turn's details open on its plan, with calls and thinking in their own tabs |
| [AGT-071](agt/agt-071.md) | A plan's and its steps' thinking is stored beside the conversation, not in their results |
<!-- /decision-index -->

## Tools, confirmation and elicitation

What the chat agent may call, which calls need a person's confirmation, and how
a call that needs input parks and resumes.

Primary code: `reporting/services/mcp_runtime.py`,
`reporting/services/mcp_builtins/`, `reporting/services/mcp_server.py`,
`reporting/services/chat_graph.py`.

<!-- decision-index:agt -->
| ID | Decision |
|----|----------|
| [AGT-001](agt/agt-001.md) | Chat tools fail closed |
| [AGT-002](agt/agt-002.md) | Progressive disclosure is a context economy, not an authorization boundary |
| [AGT-005](agt/agt-005.md) | Report configs are validated at save time |
| [AGT-031](agt/agt-031.md) | A sub-agent's tool signature is the tool's schema, composite types included |
| [AGT-050](agt/agt-050.md) | MCP forms decide existing action confirmations |
| [AGT-051](agt/agt-051.md) | Confirmation elicitation mode is an operator's choice, defaulting to URL |
| [AGT-052](agt/agt-052.md) | Modern URL elicitation has a Codex compatibility gap |
| [AGT-054](agt/agt-054.md) | Denial recovery has action and session bounds |
| [AGT-055](agt/agt-055.md) | External input parks a call and resumes through an owner action |
| [AGT-056](agt/agt-056.md) | Human-input resumes share dispatch, not approval semantics |
| [AGT-057](agt/agt-057.md) | An elicitation resume offers the finish tool, and never answers with nothing |
| [AGT-069](agt/agt-069.md) | Skills are the only way to a tool that is not a core one |
| [AGT-070](agt/agt-070.md) | A plan step can load any skill, whatever its plan names |
<!-- /decision-index -->

## Orchestration

How a turn is planned, dispatched, retried and answered: the plan graph,
fan-out, step results and synthesis.

Primary code: `reporting/services/chat_orchestrator.py`,
`reporting/temporal_workflows/chat_step_fanout.py`,
`reporting/services/chat_step_worker.py`. Measure plan shape with
`scripts/plan_probe.py`.

<!-- decision-index:agt -->
| ID | Decision |
|----|----------|
| [AGT-009](agt/agt-009.md) | Answer-only plan steps require complete evidence |
| [AGT-011](agt/agt-011.md) | An unfinished plan is discarded unless the next turn resumes it |
| [AGT-012](agt/agt-012.md) | Running out of budget must not delete what the run already found |
| [AGT-013](agt/agt-013.md) | A retry carries what the attempt fetched, not only what it wrote |
| [AGT-014](agt/agt-014.md) | A step that made calls never reports nothing, and neither does a run |
| [AGT-015](agt/agt-015.md) | What a retry is told, and what it is then judged on |
| [AGT-016](agt/agt-016.md) | The planner does not supply identifiers the request did not |
| [AGT-018](agt/agt-018.md) | A plan's independent steps are Temporal activities, not coroutines |
| [AGT-020](agt/agt-020.md) | The plan is a validated DAG, and an invalid one is replanned once |
| [AGT-023](agt/agt-023.md) | A step maps over what an earlier step discovered |
| [AGT-027](agt/agt-027.md) | Fan out over divergent work, and seed what a batch will all want |
| [AGT-032](agt/agt-032.md) | Every attempt records its trace, not only the ones cut short |
| [AGT-034](agt/agt-034.md) | What the planner is told about capabilities, and what it is not |
| [AGT-035](agt/agt-035.md) | The planner believed two false things about its own system |
| [AGT-037](agt/agt-037.md) | The answer is written once, from output that keeps its conclusion |
| [AGT-068](agt/agt-068.md) | A sub-agent is a full chat agent, one level deep |
<!-- /decision-index -->

## Models and budgets

Which model and reasoning effort a call gets, what it may spend, and how a run's
budget is reserved, shared and enforced.

Primary code: `reporting/services/chat_models.py`,
`reporting/services/chat_budget.py`, `reporting/services/model_profiles.py`,
`reporting/services/chat_orchestrator.py`. Measure with `scripts/plan_probe.py`
(plan shape, one call) and `scripts/budget_probe.py` (reserved vs actual).

<!-- decision-index:agt -->
| ID | Decision |
|----|----------|
| [AGT-017](agt/agt-017.md) | Stop useless work; do not ration all work |
| [AGT-019](agt/agt-019.md) | What a call may spend is derived from the model, never a constant |
| [AGT-021](agt/agt-021.md) | A reservation is an authorization, and contention is not exhaustion |
| [AGT-022](agt/agt-022.md) | A run is budgeted in cost; tokens are the backstop |
| [AGT-024](agt/agt-024.md) | The call ceiling is derived from the plan, not configured |
| [AGT-025](agt/agt-025.md) | Only the dimension that bounds the run is fair-shared |
| [AGT-030](agt/agt-030.md) | The call ceiling only ever fires; it never throttles |
| [AGT-033](agt/agt-033.md) | What a stage spends thinking is recorded, and graded for the two that answer once |
| [AGT-043](agt/agt-043.md) | Every stage resolves its model and effort the same way |
| [AGT-045](agt/agt-045.md) | Model families lock on first use; reasoning remains selectable |
| [AGT-046](agt/agt-046.md) | Seeded model profiles match by name and select the default first |
| [AGT-067](agt/agt-067.md) | LiteLLM grades reasoning effort; Claude's thinking is kept within a loop |
<!-- /decision-index -->

## Tracing

What a turn records as OTLP spans, and what those spans may contain.

Primary code: `reporting/services/telemetry.py`,
`reporting/services/mcp_runtime.py`, `reporting/services/mcp_builtins/sandbox.py`.

<!-- decision-index:agt -->
| ID | Decision |
|----|----------|
| [AGT-026](agt/agt-026.md) | Tracing is diagnosis, opt-in, and content-free by default |
| [AGT-028](agt/agt-028.md) | Trace the sub-agent, and recognise a rejection it has already had |
| [AGT-029](agt/agt-029.md) | A tool call is traced by its outcome, and a named rate limit is waited out |
| [AGT-047](agt/agt-047.md) | Trace content separates prompts from results and identifies skills |
<!-- /decision-index -->

## Skills and plugins

How Agent Plugins packages and their skills are identified, enabled, rendered
and bound to tools. Storage decisions are in the
[report store log](report-store.md) (STO-006 – STO-010).

Primary code: `reporting/services/plugin_packages.py`,
`reporting/services/mcp_builtins/plugins.py`,
`reporting/services/mcp_runtime.py`. Operator docs:
`docs/root/install/agent-plugins.md`.

<!-- decision-index:agt -->
| ID | Decision |
|----|----------|
| [AGT-039](agt/agt-039.md) | A rendered skill is two messages: static instructions, then its inputs |
| [AGT-040](agt/agt-040.md) | A package and a skill each have one identity |
| [AGT-041](agt/agt-041.md) | Whether a skill is on is an operator's choice, not package content |
| [AGT-042](agt/agt-042.md) | Seizu's own tools are named like any other MCP server's |
| [AGT-053](agt/agt-053.md) | One converter writes `allowed-tools`, and the parser reports the other spellings |
| [AGT-061](agt/agt-061.md) | Agent Skill `allowed-tools` is a dependency declaration in Seizu |
| [AGT-062](agt/agt-062.md) | A resource listing is a catalogue of skills, not of files |
<!-- /decision-index -->

## External MCP servers

How the agent reaches MCP servers Seizu does not host: transport, discovery,
confirmation and per-user authorization.

Primary code: `reporting/services/external_mcp.py`,
`reporting/services/external_mcp_oauth.py`,
`reporting/routes/chat_connections.py`. Operator docs:
`docs/root/install/external-mcp.md`.

<!-- decision-index:agt -->
| ID | Decision |
|----|----------|
| [AGT-010](agt/agt-010.md) | External MCP confirmation uses annotations with a local override |
| [AGT-036](agt/agt-036.md) | Package metadata comes from an external MCP, because nothing else can supply it |
| [AGT-038](agt/agt-038.md) | External discovery is memoized per stage of a turn |
| [AGT-048](agt/agt-048.md) | Gateways own upstream user grants; service tokens renew automatically — superseded by AGT-059 |
| [AGT-049](agt/agt-049.md) | External Streamable HTTP negotiates modern-first |
| [AGT-059](agt/agt-059.md) | Users delegate to Seizu through the gateway's OAuth; Seizu holds that grant |
| [AGT-060](agt/agt-060.md) | The connect callback trusts only its own browser and issuer, and one process refreshes a grant at a time |
| [AGT-063](agt/agt-063.md) | Keep HTTP connections alive between MCP requests |
| [AGT-064](agt/agt-064.md) | External tools can be looked up over MCP, but not called there |
| [AGT-065](agt/agt-065.md) | Tool listings are stored in PostgreSQL and refreshed behind use |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

agt/*
```
