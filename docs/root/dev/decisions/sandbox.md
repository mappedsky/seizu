# Sandbox decisions (`SBX`)

Decisions behind `sandbox__delegate`, the direct sandbox tools and the sandbox
session lifecycle. For how to configure and operate the sandbox, see the
[sandbox install docs](../../install/sandbox.md).

Primary code: `reporting/services/mcp_builtins/sandbox.py`,
`reporting/services/sandbox_session.py`, `reporting/services/sandbox_backend.py`,
`reporting/services/sandbox_bedrock.py`, `reporting/services/episodic_memory.py`.

<!-- decision-index:sbx -->
| ID | Decision |
|----|----------|
| [SBX-001](sbx/sbx-001.md) | The backend is a small protocol, not an E2B client |
| [SBX-002](sbx/sbx-002.md) | Oversized tool results are routed to a file by size, never by the model's choice |
| [SBX-003](sbx/sbx-003.md) | The sub-agent is bound a narrow tool set, not the catalogue — superseded by AGT-068 |
| [SBX-004](sbx/sbx-004.md) | Discovery follows `CHAT_LLM_PROGRESSIVE_DISCLOSURE` — superseded by AGT-069 |
| [SBX-005](sbx/sbx-005.md) | One sandbox per conversation, suspended between turns |
| [SBX-006](sbx/sbx-006.md) | Only terminal resume failures create a replacement sandbox |
| [SBX-007](sbx/sbx-007.md) | Error paths abandon the session; they do not destroy it |
| [SBX-008](sbx/sbx-008.md) | Session memory carries receipts, scoped to their own sandbox |
| [SBX-009](sbx/sbx-009.md) | Isolation is the safety mechanism, so there is no confirmation gate |
| [SBX-010](sbx/sbx-010.md) | Result files live under `/home/user`, never `/tmp` |
| [SBX-011](sbx/sbx-011.md) | The session is what gets reaped; the sandbox goes with it |
| [SBX-012](sbx/sbx-012.md) | A receipt describes the shape of what was saved |
| [SBX-013](sbx/sbx-013.md) | An agent's inline results are budgeted cumulatively |
| [SBX-014](sbx/sbx-014.md) | The sub-agent trims what it re-sends — superseded by AGT-068 |
| [SBX-015](sbx/sbx-015.md) | A distributed plan step attaches to the conversation's sandbox; it never owns one |
| [SBX-016](sbx/sbx-016.md) | Every agent works in the conversation's sandbox directly |
| [SBX-017](sbx/sbx-017.md) | Plugin code runs only from an immutable sandbox materialization |
| [SBX-018](sbx/sbx-018.md) | Rendering a skill never provisions a sandbox |
| [SBX-019](sbx/sbx-019.md) | Behavior shared with the outer loop lives in the wrapper, not the loop — superseded by AGT-068 |
| [SBX-020](sbx/sbx-020.md) | Caching a duplicate tool result was built, measured and reverted |
| [SBX-021](sbx/sbx-021.md) | Bedrock runs the sandbox on AgentCore Runtime, through a protocol Seizu owns and an image it does not build |
| [SBX-022](sbx/sbx-022.md) | The coding agent runs on Bedrock on a runtime of its own, through polled `exec` commands |
| [SBX-023](sbx/sbx-023.md) | A delegation that names a gated tool is refused, and the caller gets the tool — superseded by AGT-068 |
| [SBX-024](sbx/sbx-024.md) | Agents that share a sandbox keep separate Python variables |
| [SBX-025](sbx/sbx-025.md) | A conversation's sandbox is kept alive while it is in use |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

sbx/*
```
