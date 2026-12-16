# Chat agent decisions (`AGT`)

Decisions about what the chat agent may do, what it is shown, and how a turn is
driven. Cost and context shaping live in [chat context](chat-context.md);
sandbox delegation in [sandbox](sandbox.md).

The log is split by topic. IDs are global to the area, so an entry keeps its ID
whichever file holds it; find one in the index below, or with
`grep -rn '^## AGT-019' docs/root/dev/decisions/`.

| Topic | Covers |
|-------|--------|
| [Turns and runs](chat-agent/runs.md) | Admitting, delivering and storing a turn; headless and scheduled runs; query-console generation |
| [Tools, confirmation and elicitation](chat-agent/tools.md) | What chat may call, what needs confirmation, how a call that needs input parks and resumes |
| [Orchestration](chat-agent/orchestration.md) | Planning, the plan graph, fan-out, expansion, retries and synthesis |
| [Models and budgets](chat-agent/models-and-budgets.md) | Model and effort resolution, output ceilings, reservations, cost and call budgets, model profiles |
| [Tracing](chat-agent/tracing.md) | What spans record and what they may contain |
| [Skills and plugins](chat-agent/skills.md) | Package and skill identity, enablement, rendering, `allowed-tools` |
| [External MCP servers](chat-agent/external-mcp.md) | Transport, discovery, confirmation and per-user OAuth for external MCP |

<!-- decision-index -->
| ID | Decision | Topic |
|----|----------|-------|
| [AGT-001](chat-agent/tools.md#agt-001) | Chat tools fail closed | [tools](chat-agent/tools.md) |
| [AGT-002](chat-agent/tools.md#agt-002) | Progressive disclosure is a context economy, not an authorization boundary | [tools](chat-agent/tools.md) |
| [AGT-003](chat-agent/runs.md#agt-003) | Message tags exclude messages from context without deleting them | [runs](chat-agent/runs.md) |
| [AGT-004](chat-agent/runs.md#agt-004) | Thread ids are namespaced server-side | [runs](chat-agent/runs.md) |
| [AGT-005](chat-agent/tools.md#agt-005) | Report configs are validated at save time | [tools](chat-agent/tools.md) |
| [AGT-006](chat-agent/runs.md#agt-006) | Headless runs execute as the schedule's creator, with permission-based bypass | [runs](chat-agent/runs.md) |
| [AGT-007](chat-agent/runs.md#agt-007) | Scheduled chats run on Temporal, and their sessions are not chat sessions | [runs](chat-agent/runs.md) |
| [AGT-008](chat-agent/runs.md#agt-008) | An interactive turn is detached from the connection watching it | [runs](chat-agent/runs.md) |
| [AGT-009](chat-agent/orchestration.md#agt-009) | Answer-only plan steps require complete evidence | [orchestration](chat-agent/orchestration.md) |
| [AGT-010](chat-agent/external-mcp.md#agt-010) | External MCP confirmation uses annotations with a local override | [external-mcp](chat-agent/external-mcp.md) |
| [AGT-011](chat-agent/orchestration.md#agt-011) | An unfinished plan is discarded unless the next turn resumes it | [orchestration](chat-agent/orchestration.md) |
| [AGT-012](chat-agent/orchestration.md#agt-012) | Running out of budget must not delete what the run already found | [orchestration](chat-agent/orchestration.md) |
| [AGT-013](chat-agent/orchestration.md#agt-013) | A retry carries what the attempt fetched, not only what it wrote | [orchestration](chat-agent/orchestration.md) |
| [AGT-014](chat-agent/orchestration.md#agt-014) | A step that made calls never reports nothing, and neither does a run | [orchestration](chat-agent/orchestration.md) |
| [AGT-015](chat-agent/orchestration.md#agt-015) | What a retry is told, and what it is then judged on | [orchestration](chat-agent/orchestration.md) |
| [AGT-016](chat-agent/orchestration.md#agt-016) | The planner does not supply identifiers the request did not | [orchestration](chat-agent/orchestration.md) |
| [AGT-017](chat-agent/models-and-budgets.md#agt-017) | Stop useless work; do not ration all work | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-018](chat-agent/orchestration.md#agt-018) | A plan's independent steps are Temporal activities, not coroutines | [orchestration](chat-agent/orchestration.md) |
| [AGT-019](chat-agent/models-and-budgets.md#agt-019) | What a call may spend is derived from the model, never a constant | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-020](chat-agent/orchestration.md#agt-020) | The plan is a validated DAG, and an invalid one is replanned once | [orchestration](chat-agent/orchestration.md) |
| [AGT-021](chat-agent/models-and-budgets.md#agt-021) | A reservation is an authorization, and contention is not exhaustion | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-022](chat-agent/models-and-budgets.md#agt-022) | A run is budgeted in cost; tokens are the backstop | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-023](chat-agent/orchestration.md#agt-023) | A step maps over what an earlier step discovered | [orchestration](chat-agent/orchestration.md) |
| [AGT-024](chat-agent/models-and-budgets.md#agt-024) | The call ceiling is derived from the plan, not configured | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-025](chat-agent/models-and-budgets.md#agt-025) | Only the dimension that bounds the run is fair-shared | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-026](chat-agent/tracing.md#agt-026) | Tracing is diagnosis, opt-in, and content-free by default | [tracing](chat-agent/tracing.md) |
| [AGT-027](chat-agent/orchestration.md#agt-027) | Fan out over divergent work, and seed what a batch will all want | [orchestration](chat-agent/orchestration.md) |
| [AGT-028](chat-agent/tracing.md#agt-028) | Trace the sub-agent, and recognise a rejection it has already had | [tracing](chat-agent/tracing.md) |
| [AGT-029](chat-agent/tracing.md#agt-029) | A tool call is traced by its outcome, and a named rate limit is waited out | [tracing](chat-agent/tracing.md) |
| [AGT-030](chat-agent/models-and-budgets.md#agt-030) | The call ceiling only ever fires; it never throttles | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-031](chat-agent/tools.md#agt-031) | A sub-agent's tool signature is the tool's schema, composite types included | [tools](chat-agent/tools.md) |
| [AGT-032](chat-agent/orchestration.md#agt-032) | Every attempt records its trace, not only the ones cut short | [orchestration](chat-agent/orchestration.md) |
| [AGT-033](chat-agent/models-and-budgets.md#agt-033) | What a stage spends thinking is recorded, and graded for the two that answer once | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-034](chat-agent/orchestration.md#agt-034) | What the planner is told about capabilities, and what it is not | [orchestration](chat-agent/orchestration.md) |
| [AGT-035](chat-agent/orchestration.md#agt-035) | The planner believed two false things about its own system | [orchestration](chat-agent/orchestration.md) |
| [AGT-036](chat-agent/external-mcp.md#agt-036) | Package metadata comes from an external MCP, because nothing else can supply it | [external-mcp](chat-agent/external-mcp.md) |
| [AGT-037](chat-agent/orchestration.md#agt-037) | The answer is written once, from output that keeps its conclusion | [orchestration](chat-agent/orchestration.md) |
| [AGT-038](chat-agent/external-mcp.md#agt-038) | External discovery is memoized per turn, cached across turns only on request | [external-mcp](chat-agent/external-mcp.md) |
| [AGT-039](chat-agent/skills.md#agt-039) | A rendered skill is two messages: static instructions, then its inputs | [skills](chat-agent/skills.md) |
| [AGT-040](chat-agent/skills.md#agt-040) | A package and a skill each have one identity | [skills](chat-agent/skills.md) |
| [AGT-041](chat-agent/skills.md#agt-041) | Whether a skill is on is an operator's choice, not package content | [skills](chat-agent/skills.md) |
| [AGT-042](chat-agent/skills.md#agt-042) | Seizu's own tools are named like any other MCP server's | [skills](chat-agent/skills.md) |
| [AGT-043](chat-agent/models-and-budgets.md#agt-043) | Every stage resolves its model and effort the same way | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-044](chat-agent/runs.md#agt-044) | Thinking is streamed as a detail, and filed by the phase that produced it | [runs](chat-agent/runs.md) |
| [AGT-045](chat-agent/models-and-budgets.md#agt-045) | Model families lock on first use; reasoning remains selectable | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-046](chat-agent/models-and-budgets.md#agt-046) | Seeded model profiles match by name and select the default first | [models-and-budgets](chat-agent/models-and-budgets.md) |
| [AGT-047](chat-agent/tracing.md#agt-047) | Trace content separates prompts from results and identifies skills | [tracing](chat-agent/tracing.md) |
| [AGT-048](chat-agent/external-mcp.md#agt-048) | Gateways own upstream user grants; service tokens renew automatically — superseded by AGT-059 | [external-mcp](chat-agent/external-mcp.md) |
| [AGT-049](chat-agent/external-mcp.md#agt-049) | External Streamable HTTP negotiates modern-first | [external-mcp](chat-agent/external-mcp.md) |
| [AGT-050](chat-agent/tools.md#agt-050) | MCP forms decide existing action confirmations | [tools](chat-agent/tools.md) |
| [AGT-051](chat-agent/tools.md#agt-051) | Confirmation elicitation mode is an operator's choice, defaulting to URL | [tools](chat-agent/tools.md) |
| [AGT-052](chat-agent/tools.md#agt-052) | Modern URL elicitation has a Codex compatibility gap | [tools](chat-agent/tools.md) |
| [AGT-053](chat-agent/skills.md#agt-053) | One converter writes `allowed-tools`, and the parser reports the other spellings | [skills](chat-agent/skills.md) |
| [AGT-054](chat-agent/tools.md#agt-054) | Denial recovery has action and session bounds | [tools](chat-agent/tools.md) |
| [AGT-055](chat-agent/tools.md#agt-055) | External input parks a call and resumes through an owner action | [tools](chat-agent/tools.md) |
| [AGT-056](chat-agent/tools.md#agt-056) | Human-input resumes share dispatch, not approval semantics | [tools](chat-agent/tools.md) |
| [AGT-057](chat-agent/tools.md#agt-057) | An elicitation resume offers the finish tool, and never answers with nothing | [tools](chat-agent/tools.md) |
| [AGT-058](chat-agent/runs.md#agt-058) | Console query generation is one model call, not a headless chat turn | [runs](chat-agent/runs.md) |
| [AGT-059](chat-agent/external-mcp.md#agt-059) | Users delegate to Seizu through the gateway's OAuth; Seizu holds that grant | [external-mcp](chat-agent/external-mcp.md) |
| [AGT-060](chat-agent/external-mcp.md#agt-060) | The connect callback trusts only its own browser and issuer, and one process refreshes a grant at a time | [external-mcp](chat-agent/external-mcp.md) |
| [AGT-061](chat-agent/skills.md#agt-061) | Agent Skill `allowed-tools` is a dependency declaration in Seizu | [skills](chat-agent/skills.md) |
| [AGT-062](chat-agent/skills.md#agt-062) | A resource listing is a catalogue of skills, not of files | [skills](chat-agent/skills.md) |
| [AGT-063](chat-agent/external-mcp.md#agt-063) | Keep HTTP connections alive between MCP requests | [external-mcp](chat-agent/external-mcp.md) |
<!-- /decision-index -->

```{toctree}
:hidden:

chat-agent/runs
chat-agent/tools
chat-agent/orchestration
chat-agent/models-and-budgets
chat-agent/tracing
chat-agent/skills
chat-agent/external-mcp
```
