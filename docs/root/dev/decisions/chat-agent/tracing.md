# Chat agent: tracing (`AGT`)

What a turn records as OTLP spans, and what those spans may contain. Part of the
[chat agent log](../chat-agent.md); IDs are shared across its files.

Primary code: `reporting/services/telemetry.py`,
`reporting/services/mcp_runtime.py`, `reporting/services/mcp_builtins/sandbox.py`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [AGT-026](#agt-026) | Tracing is diagnosis, opt-in, and content-free by default |
| [AGT-028](#agt-028) | Trace the sub-agent, and recognise a rejection it has already had |
| [AGT-029](#agt-029) | A tool call is traced by its outcome, and a named rate limit is waited out |
| [AGT-047](#agt-047) | Trace content separates prompts from results and identifies skills |
<!-- /decision-index -->

<a id="agt-026"></a>

## AGT-026 — Tracing is diagnosis, opt-in, and content-free by default

**Applies to:** `reporting/services/telemetry.py`, `chat_graph._run_llm_tool_turn`,
`chat_orchestrator._dispatch_batch` / `_run_worker_step_with_session` /
`_expand_mapped_steps`, the Temporal client and worker; `TELEMETRY_*`

Spans cover the turn, dispatch batches, plan steps, expansions and every model
call, over OTLP to any collector. Off unless `TELEMETRY_OTLP_ENDPOINT` is set.

- **The Temporal interceptor is what makes it useful.** A turn spans the web service, a worker activity and step activities on other replicas (AGT-018); `TracingInterceptor` on client and worker joins them into one tree.
- **Content is opt-in** (`TELEMETRY_RECORD_CONTENT`; `telemetry.content()` returns `""` otherwise). Traces would carry graph rows, tool output and the user's words to wherever the collector is. Exceptions are recorded by **type**, since their messages carry tool output.
- **Never load-bearing.** `configure()` swallows failures, spans are no-ops when off, and budgets read `chat_budget`. A run spends the same whether or not the collector is reachable.
- **Not metrics.** Step ids are content-derived; derive aggregate counters in the backend.
- **Local collector:** `make otel_enable`/`otel_disable` toggle the `tracing` profile via `OTEL_COLLECTOR_ENABLED`, independent of `TELEMETRY_ENABLED` (a remote endpoint needs no local collector). `make down` includes every profile so disable-then-restart stops optional services.

**First result:** on a 208s turn one planner call was **54%** (112.5s), both
parallel dispatch batches 30%, synthesis 12% — invisible before, since the
planner has no step of its own.

<a id="agt-028"></a>

## AGT-028 — Trace the sub-agent, and recognise a rejection it has already had

**Applies to:** `mcp_builtins/sandbox.py::_ToolMessageNormalizingModel.ainvoke`;
`chat_orchestrator._same_rejection`, `_SAME_REJECTION_SIMILARITY`,
`_SAME_REJECTION_MIN_TOKENS`, `_prepare_retries`

**The sub-agent is traced at its budget reservation.** Its calls go through
`create_react_agent` and never reach `_run_llm_tool_turn`, so one turn showed 51
`llm` spans against 107 ledger calls — the missing 56 were ~60% of cost. The
reservation in `_ToolMessageNormalizingModel.ainvoke` is the one place every
inner call passes.

**A reworded rejection is the same rejection.** AGT-017's repeat guard compared
verdicts with `==`, and a verifier rewords every time; a step failed three times
for one unfixable gap. Jaccard over content words, on real verdicts: the same
rejection reworded 0.500, different "incomplete" complaints 0.103, unrelated
0.022. The threshold `0.4` sits in that gap. Below `_SAME_REJECTION_MIN_TOKENS`
the comparison stays exact — two different terse rejections scored exactly
0.400, caught by an existing test. A false positive ends a step a retry might
save; a false negative wastes an attempt, and the latter is what was observed.

<a id="agt-029"></a>

## AGT-029 — A tool call is traced by its outcome, and a named rate limit is waited out

**Applies to:** `mcp_runtime._guarded`, `mcp_builtins/sandbox.py` sub-agent tool
wrapper; `external_mcp.call_tool` / `_call_tool_once` / `_rate_limit_delay`,
`MCP_EXTERNAL_RATE_LIMIT_*`

**Tool calls carry an `outcome`** — `ok`, `error` or the block reason — traced
at `_guarded` (built-in, user-defined and external tools) and the sub-agent's
tool wrapper (the sandbox's own tools). One turn had 21 errored tool results and
no span showing any. Error text is content.

**Don't compare two runs' cost without checking upstream conditions.** Two runs
of one request had median external calls of 1,272ms vs 544ms; one absorbed
GitHub's code-search limit as throttling, the other as five named refusals and
19 errored calls.

**A named rate limit is waited out.** A refusal like `"Retry after 44s"` arrived
as ordinary tool output and the sub-agent called straight back into the closed
window (13 of 34 searches in one turn). `call_tool` reads the delay from the
refusal, bounded by a retry count, a cap past which it hands the refusal back
(one call must not sleep through `SANDBOX_TIMEOUT_SECONDS`), and a default for
limits naming no delay. Non-rate-limit errors are never retried.

**A non-zero shell exit is output, not a fault.** E2B raises on any non-zero exit
(`grep` finding nothing exits 1), which ended the whole delegation and lost its
results — twice in one turn. `run_bash` returns stdout, stderr and the exit code
(stated only when non-zero). E2B's `TimeoutException` is a separate exception
and is reported too, in words, since E2B keeps none of the output.
`run_bash_streaming` still raises: in remediation a non-zero exit is a failed
build.

<a id="agt-047"></a>

## AGT-047 — Trace content separates prompts from results and identifies skills

**Applies to:** `telemetry.py`, chat model/tool spans, skill prompt metadata;
`TELEMETRY_RECORD_CONTENT`, `TELEMETRY_RECORD_PROMPTS`,
`TELEMETRY_CONTENT_MAX_CHARS`

Skill identity (id, name, immutable revision) is non-content metadata, inherited
from the rendered skill by its step and descendant spans. Tool arguments and
results follow `TELEMETRY_RECORD_CONTENT`; system prompts, model inputs and
rendered skill bodies need `TELEMETRY_RECORD_PROMPTS`. Both are off by default
and share one per-attribute bound.

**Why:** output-only traces show a bad answer but not what led to it, and spans
without revision identity cannot compare a skill before and after a change.
Prompts are far more sensitive than bounded action evidence, so accepting one
must not imply the other.
