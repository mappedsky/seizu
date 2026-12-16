# Chat context and cost decisions (`CTX`)

Decisions about how much the chat agent sends to a model, what it costs, and why
the request is shaped the way it is. For the settings themselves, see the
[chat install docs](../../install/chat.md).

Primary code: `reporting/services/chat_context.py`,
`reporting/services/chat_budget.py`, `reporting/services/chat_graph.py`.

<!-- decision-index:ctx -->
| ID | Decision |
|----|----------|
| [CTX-001](ctx/ctx-001.md) | Context is budgeted in tokens against the model's own window |
| [CTX-002](ctx/ctx-002.md) | The whole request is fitted, and overflow is retried once against what was sent |
| [CTX-003](ctx/ctx-003.md) | Cross-turn history is compacted, not truncated, and deterministically |
| [CTX-004](ctx/ctx-004.md) | Volatile content goes last, never in the system prompt |
| [CTX-005](ctx/ctx-005.md) | Anthropic needs explicit cache breakpoints |
| [CTX-006](ctx/ctx-006.md) | What the prefix contains matters more than the marks |
| [CTX-007](ctx/ctx-007.md) | Cache diagnostics are ours, because Anthropic's are unreachable |
| [CTX-008](ctx/ctx-008.md) | Budgeting is cache-aware, but reservations are not discounted |
| [CTX-009](ctx/ctx-009.md) | Measure with the harness, never single runs |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

ctx/*
```
