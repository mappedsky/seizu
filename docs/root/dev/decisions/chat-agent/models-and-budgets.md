# Chat agent: models and budgets (`AGT`)

Which model and reasoning effort a call gets, what it may spend, and how a run's
budget is reserved, shared and enforced. Part of the
[chat agent log](../chat-agent.md); IDs are shared across its files.

Primary code: `reporting/services/chat_models.py`,
`reporting/services/chat_budget.py`, `reporting/services/model_profiles.py`,
`reporting/services/chat_orchestrator.py`. Measure with `scripts/plan_probe.py`
(plan shape, one call) and `scripts/budget_probe.py` (reserved vs actual).

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [AGT-017](#agt-017) | Stop useless work; do not ration all work |
| [AGT-019](#agt-019) | What a call may spend is derived from the model, never a constant |
| [AGT-021](#agt-021) | A reservation is an authorization, and contention is not exhaustion |
| [AGT-022](#agt-022) | A run is budgeted in cost; tokens are the backstop |
| [AGT-024](#agt-024) | The call ceiling is derived from the plan, not configured |
| [AGT-025](#agt-025) | Only the dimension that bounds the run is fair-shared |
| [AGT-030](#agt-030) | The call ceiling only ever fires; it never throttles |
| [AGT-033](#agt-033) | What a stage spends thinking is recorded, and graded for the two that answer once |
| [AGT-043](#agt-043) | Every stage resolves its model and effort the same way |
| [AGT-045](#agt-045) | Model families lock on first use; reasoning remains selectable |
| [AGT-046](#agt-046) | Seeded model profiles match by name and select the default first |
<!-- /decision-index -->

<a id="agt-017"></a>

## AGT-017 — Stop useless work; do not ration all work

**Applies to:** `_step_thresholds`, `_looks_stuck` / `_note_call_signature` in
`_run_worker_step`, `_prepare_retries`, `_stuck_notice` in `sandbox.py`;
`CHAT_ORCHESTRATOR_STEP_SHARE_HARD_MULTIPLE`,
`CHAT_ORCHESTRATOR_STUCK_CALL_WINDOW`, `SANDBOX_STUCK_REPEAT_LIMIT`

A spend ceiling cannot tell looping from working, so loops are detected as
themselves and the per-step share is a signal, not the cut.

- **The step share degrades, it doesn't end.** The hard multiple is 3.0: crossing the share still tells the step to converge, but an uncontended step may use what the run can spend. At 1.0, **four of four** CVE-reachability runs stopped on the step share with ~80% of the run budget and ~84% of the cost budget unspent. (An earlier three-arm sweep saw no quality difference between multiples, but never measured one genuinely large step.)
- **Within a step:** a full window (`CHAT_ORCHESTRATOR_STUCK_CALL_WINDOW`, 8) of calls with nothing new stops the step terminally; it keeps its evidence and still summarizes. A full window is required so polling or re-reading doesn't trip it.
- **Across attempts:** a rejection already given once and not addressed is terminal (3 of 4 attempts in one run restated the same verdict).
- **Inside a delegation:** `SANDBOX_STUCK_REPEAT_LIMIT` (3) consecutive already-answered calls escalate to "stop and report".

**Why not a tighter cap:** work cut while answering a hard question is redone
next turn from a cold context, and the failed run is a total loss. Cheap
detection of useless work is what makes useful expensive runs affordable; the
cost budget (`CHAT_RUN_COST_BUDGET_USD`) is the runaway guard.

<a id="agt-019"></a>

## AGT-019 — What a call may spend is derived from the model, never a constant

**Applies to:** `reporting/services/chat_models.py`, `chat_graph.build_chat_model`
/ `get_chat_model`, `chat_context.max_output_tokens`,
`chat_orchestrator._structured_invoke`; `CHAT_LLM_MAX_TOKENS`,
`CHAT_LLM_MAX_OUTPUT_TOKENS_CAP`, `CHAT_LLM_*_REASONING_EFFORT`,
`CHAT_ORCHESTRATOR_PLANNER_MAX_TOKENS`

A `ModelSpec` (model id, output ceiling, reasoning effort) is resolved once per
call and passed down. The ceiling is `min(CHAT_LLM_MAX_OUTPUT_TOKENS_CAP, the
model's max_output_tokens)` from litellm. `CHAT_LLM_MAX_TOKENS` and
`CHAT_ORCHESTRATOR_PLANNER_MAX_TOKENS` default to `0` = derive; a set value is
still clamped.

**Why:** on a reasoning model thinking and answer share one allowance, so a low
ceiling yields *no* answer, indistinguishable from failure. At
`CHAT_LLM_MAX_TOKENS=4096` on `deepseek-v4-pro` every planner call returned
`chars=0, finish_reason=length` and fell back to one step — silently disabling
all orchestrator parallelism (AGT-018), visible only in `run_errors`:

| `max_tokens` | real plans | widest batch |
|---|---|---|
| 4,096 | **0/3** | 1 |
| 16,384 | 3/3 | 4 |
| 32,768 | 3/3 | 4 |

The planner emits 5,798–13,058 output tokens per call there. A constant is also
wrong in both directions: models report ceilings from 16,384 (`gpt-4o`) to
393,216 (`deepseek-v4-pro`), and providers **refuse** an over-ceiling request
rather than reduce it.

**Don't:** reintroduce a default output size at a call site (`_structured_invoke`
defaulted to 1,024, one hard question from the same failure).

### Reasoning effort is rendered per provider

`reasoning_effort` is the portable intent, but litellm's mapping collapses every
level to one value on DeepSeek and Anthropic. `chat_models.reasoning_kwargs`
renders it into what each provider grades on, in the one resolver that already
knows the model:

| Provider | Rendered from `low` |
|---|---|
| OpenAI | `reasoning_effort="low"` |
| Gemini | `reasoning_effort="low"` → `thinkingBudget` |
| Anthropic | `thinking={"type":"enabled","budget_tokens":N}` — a share of the call's ceiling, ≥1024, ≤ half the ceiling |
| DeepSeek | `extra_body={"reasoning_effort":"low"}` |

- **It must go through `model_kwargs`.** `ChatLiteLLM` silently swallows `reasoning_effort` as a constructor argument; it shipped that way first and every measurement against it measured nothing. Never send `thinking` directly.
- **`litellm.drop_params` is False**, so an unsupported parameter raises: the `supports_reasoning` gate in `chat_models.resolve` is load-bearing.
- **Temperature is refused in two places, silently.** OpenAI reasoning models reject it (litellm's capability report says otherwise, so `chat_models` asks the parameter transform and caches it); Anthropic thinking requires 1.0. `temperature_for` returns `None` or `1.0` accordingly.
- **Effort keys on stage, not only role.** `worker_summary`/`worker_summary_retry` run on the worker's model with their own effort (inheriting when unset): every "reasoning ate the allowance" failure was a transcription pass, not a decision.
- **Reasoning must survive replay.** A tool-calling message is replayed with DeepSeek's `reasoning_content` and Anthropic's signed `thinking_blocks`, both in `additional_kwargs`, where `_strip_reasoning_context`'s flattening can't reach. The Anthropic tool-loop path is written to what litellm reads and **unverified** against a real key.
- **The spec is the cache key, and it travels.** `build_chat_model` is memoized on the spec (a role-keyed cache would hand one user's model to another), and distributed steps carry the admitted spec rather than re-resolving worker-side.

### What effort is worth, by stage

- **Router:** defaults to `none`. 21/21 routes correct either way, median output 78 → 37 tokens.
- **Planner: not takeable from a probe.** Reasoning off used 7.7× fewer planner tokens (8,439 → 1,093) at the same plan width, but lost the shared prefetch step the per-CVE steps depended on. End to end (3 samples each) it cost **more** — 1,107k vs 846k tokens, $0.329 vs $0.271 — though faster (684s vs 1,019s). A stage whose output is one value can be measured by a probe; a stage whose output shapes everything downstream needs an end-to-end run.
- **Other defaults are empty.** On DeepSeek the router routed 21/21 and the planner planned width 4 at every level, and `none` produced *more* visible output (11k vs 6.5k) by writing its thinking into the answer. The install docs' per-stage table is guidance for graded providers, not defaults. **Don't** ship it as defaults without measuring on that provider.

<a id="agt-021"></a>

## AGT-021 — A reservation is an authorization, and contention is not exhaustion

**Applies to:** `chat_budget.BudgetController.reserve` / `_authorize_locked` /
`projected_output_tokens`, `chat_graph._run_llm_tool_turn` and
`_structured_decision`, `mcp_builtins/sandbox.py` `ainvoke`;
`CHAT_BUDGET_OUTPUT_ESTIMATE_TOKENS`, `CHAT_BUDGET_OUTPUT_ESTIMATE_SAFETY`,
`CHAT_BUDGET_CONTENTION_WAIT_SECONDS`, `CHAT_RUN_COST_BUDGET_USD`

**1. Reserve what a call will emit, not what it may.** Every call booked its
output ceiling (32,768), summed across calls in flight, so parallel steps
reserved most of a run before emitting a token. Measured: the router's
reservation was **762×** its output (43–46 tokens), the planner's 4.4× and 11.8×
(7,490 then 2,779 tokens — identical calls differing threefold). Meanwhile the
sandbox, 69–84% of a delegating turn's usage, reserved `CHAT_LLM_MAX_TOKENS`=0.
`projected_output_tokens` now returns an EWMA of observed output per phase
*family* (`worker:s1` and `worker:s2` share one) × `…_ESTIMATE_SAFETY`, floored at
256, capped at the model ceiling, seeded by `…_ESTIMATE_TOKENS`. Committed spend
is exact, so an under-reservation (the cold seed can be 0.5×) self-corrects on
commit and an outlier lands in the finalization reserve. The context window is
still fitted against the *ceiling*.

**2. Contention waits; only committed spend ends a run.** Over-limit *committed*
spend raises and finalizes; over-limit *in-flight* estimates return a reason, and
`reserve` waits (up to `CHAT_BUDGET_CONTENTION_WAIT_SECONDS`) and re-authorizes
against actuals. Before, a temporary burst called `begin_finalization`, which is
permanent — so going wider made a run likelier to abandon itself. The same holds
for step scopes. **The call count never waits**: a commit raises `llm_calls` by
exactly what it removes from in-flight.

**3. Cost is the runaway guard, defaulting to $2.00 per run** (AGT-022).

**Measured** on two four-step turns: reserved vs actual output fell from a flat
32,768 per call to **2.4×** overall (80,588 booked, 32,981 emitted); the worst
ratio left is the router's cold first call (152×). Contention never fired —
honest reservations make it rare; unit tests cover the wait. The 400,000-token
run still exhausted tokens at 88% while spending **5.6% of its cost limit**,
which led to AGT-022.

**Unchanged:** a distributed grant is still a hard cut (AGT-018), and loop
detection still stops useless work (AGT-017).

<a id="agt-022"></a>

## AGT-022 — A run is budgeted in cost; tokens are the backstop

**Applies to:** `chat_budget.BudgetController.open_scope` / `scope_exhausted` /
`scope_cost_spend` / `remaining_normal_cost_usd` / `_authorize_locked`,
`chat_budget.derived_token_ceiling`, `chat_orchestrator._StepThresholds` /
`_step_thresholds` / `_grant_for` / `_dimension_share`, `chat_step_worker`;
`CHAT_RUN_COST_BUDGET_USD`, `CHAT_RUN_TOKEN_BUDGET`,
`CHAT_RUN_UNPRICED_TOKEN_BUDGET`

`CHAT_RUN_COST_BUDGET_USD` bounds the run and, through a share, each step.
`CHAT_RUN_TOKEN_BUDGET` defaults to `0` = derive: **no token ceiling** when a
cost budget is set and litellm prices the model (`ModelCapability.priced`), and
`CHAT_RUN_UNPRICED_TOKEN_BUDGET` when it cannot. A positive value pins it;
zeroing both budgets means no limit.

**Why cost:** token prices vary ~100× across models, and degrading to
`CHAT_LLM_ECONOMY_MODEL` changes a run's token price mid-run. A run that ended
on 400,000 tokens had spent $0.056 of $1.00 (AGT-021).

**Why the backstop is derived:** a run cost $0.126 per million tokens, so $2.00
is ~16M tokens and a fixed 2M backstop is eight times tighter than the budget it
backs (it ended a run at 10% of cost); on a frontier model 2M is ~$30, five times
too loose. Same argument as AGT-019 and AGT-024. If a model reports as priced
but costs zero at runtime, nothing bounds total tokens — set
`CHAT_RUN_TOKEN_BUDGET` explicitly on a gateway that renames a priced model.

- **A scope carries a cost ceiling beside its token pair**, and `scope_exhausted` / `scope_soft_limit_reached` are true when **either** binds. Without that, letting cost bind would have removed step-level bounding: one step could spend the whole run.
- **A dimension at zero does not bound.** `_step_thresholds` returns `_StepThresholds` with no token bound when tokens are unbudgeted; the complexity floor applies only when neither dimension is set.
- **`_dimension_share` takes the wave-aware divisor** (AGT-020), so all dimensions slice a bottleneck the same way. Distributed grants carry a cost ceiling too, and cost contention waits like tokens (AGT-021).

**Verified** with a $0.03 budget: a step stopped on its cost share ($0.0056),
the run ended on cost at 4.5% of its token backstop, and still delivered a
3,397-character partial answer (AGT-012).

<a id="agt-024"></a>

## AGT-024 — The call ceiling is derived from the plan, not configured

**Applies to:** `chat_budget.derived_call_ceiling`,
`BudgetController.set_planned_steps`, `_refresh_remaining_estimate`;
`CHAT_RUN_MAX_LLM_CALLS`, `CHAT_RUN_LLM_CALLS_PER_STEP`

`CHAT_RUN_MAX_LLM_CALLS` defaults to `0` = derive:
`8 + CHAT_RUN_LLM_CALLS_PER_STEP × steps`, recomputed wherever the plan changes,
expansion included. A positive value pins it; zeroing both disables it.

**Why:** cost and tokens bound spend (AGT-022) and loop detection catches loops
(AGT-017); a fixed call count bounds only **plan size**. 64 was set when plans
had at most eight steps; with expansion (AGT-023) a run ended on 120 calls at
**28% of its cost budget**.

**Only ever raises** (`set_planned_steps`): a shrinking plan would otherwise
finalize a run retroactively. Per-step sizing is AGT-030.

<a id="agt-025"></a>

## AGT-025 — Only the dimension that bounds the run is fair-shared

**Applies to:** `chat_orchestrator._cost_is_primary`, `_grant_for`,
`_step_thresholds`, `_dimension_share`, `_terminal_status`, `_verify_step`,
`chat_budget.grant_ledger`

Found on an expanded plan (AGT-023):

1. **A backstop divided N ways stops being one.** Slicing both dimensions by the schedule divisor turned a 2M-token backstop into ~66k per step on a 17-step plan; later steps were cut before summarizing with **87% of the cost budget unspent**. The schedule divisor is fairness; batch width is what keeps concurrent grants disjoint. When cost is primary, tokens keep **only the batch-width bound**. **Don't** grant each step the whole remainder instead: grants must stay disjoint (AGT-018), and cost never binds on a model LiteLLM cannot price.
2. **A step that used its share is not a run that ran out.** A step-level stop carries `budget_step_share`, reports `partial` and says so — the difference between "raise the budget" and "the plan has more steps than room". It had reported `budget_exhausted` at 13% of cost spent.
3. **Grants withhold the finalization reserve** on cost and calls, as tokens always did (`grant_ledger` had `reserve_cost_usd=0.0`), or a cost-bound step is cut with nothing to show (AGT-012).

<a id="agt-030"></a>

## AGT-030 — The call ceiling only ever fires; it never throttles

**Applies to:** `chat_budget._refresh_mode_locked`, `derived_call_ceiling`;
`chat_orchestrator._grant_for` / `_calls_are_primary`;
`CHAT_RUN_LLM_CALLS_PER_STEP`, `CHAT_RUN_UNPRICED_LLM_CALLS_PER_STEP`

The call ceiling is a loop guard (AGT-024), so:

- **It is out of the soft-limit calculation.** A turn crossed 0.75 on calls alone (135 of 176) at **17.6% of cost** and went `degraded` — skipping optional steps and downgrading worker and synthesizer to the economy model. The hard stop is all it does.
- **It takes the batch-width bound, not the schedule divisor** (AGT-025's finding one dimension over: 176 calls became 6 for a step needing ~20). Only when neither cost nor tokens is budgeted is it fair-shared (`_calls_are_primary`).
- **It sits above the maximum, not the median.** A delegating step makes ~13.4 sub-agent calls plus its own loop, summary and verifier — about 20. The per-step figure is 96 where cost can bind and `CHAT_RUN_UNPRICED_LLM_CALLS_PER_STEP` (24) where it cannot; zeroing the priced figure disables the dimension.

**Why not just raise the number:** that would be the third re-fit (64 → 120 →
`8 + 24n`). Cost bounds what progress costs, timeouts bound how long, and
`_looks_stuck` bounds going nowhere; the ceiling is for cheap, fast,
novel-every-time uselessness, sized so reaching it is itself the evidence.
`_looks_stuck` matches exact tool-plus-arguments, so 88 distinct fruitless
searches pass it — widen that if a progress signal is wanted.

<a id="agt-033"></a>

## AGT-033 — What a stage spends thinking is recorded, and graded for the two that answer once

**Applies to:** `chat_budget.LlmUsage.reasoning_tokens` / `usage_from_message`,
`chat_models.applied_reasoning_effort`, the `llm` span in
`chat_graph._run_llm_tool_turn` and the sub-agent span in `sandbox.py`;
`CHAT_LLM_PLANNER_REASONING_EFFORT`, `CHAT_LLM_SYNTHESIZER_REASONING_EFFORT`

Spans carry reasoning tokens (`output_token_details.reasoning`, a subset of
`output_tokens`) and the effort read off `model_kwargs`
(`applied_reasoning_effort`) — what the provider was told, not what was
configured. The sub-agent doesn't stream, so its span reads `reasoning_content`
off the finished message.

**Why:** a slow stage looked like a slow model. On one 1,194s turn the planner
(110s, 6,621 output tokens for a sub-1,000-token plan) and synthesizer (229s,
10,084 out for ~2,400 tokens of answer) were **27% of wall clock for 3 of ~70
calls**, mostly thinking. Sub-agent deliberation (141–144s per parallel step)
was visible only as a token count.

**Levels are the provider's, and not all distinct.** Six samples per level on
`deepseek-v4-pro`, median reasoning tokens: unset 179, **low 104**, medium 229,
high 212. DeepSeek collapses medium/high/xhigh into its default, so only `low`
separates. Planner and synthesizer are therefore set to **`low`**. Measure
reasoning tokens rather than trusting a level's name; those samples used a
trivial prompt, so they define the levels, not the workload. The risk to watch
is plan shape (check with `plan_probe.py`), not AGT-019's truncation, which was a
ceiling problem.

<a id="agt-043"></a>

## AGT-043 — Every stage resolves its model and effort the same way

**Applies to:** `_get_sandbox_model`, `chat_models.model_id_for_role`,
`_STAGE_PARENT`, `CHAT_LLM_ROUTER_MODEL`, `CHAT_LLM_SANDBOX_REASONING_EFFORT`

The sandbox sub-agent resolves through `chat_models.resolve("sandbox_subagent")`
like every other stage, with its derived ceiling and temperature rules. A
stage's own model wins before its parent's, and the router has its own model
setting.

**Why:** it built `ChatLiteLLM` itself when `SANDBOX_LLM_MODEL` was set, so no
effort setting could reach the highest-volume stage. Graded `low` it went from
955 to 422 reasoning tokens and 11.2s to 7.4s per call — about half the tokens
and a third off a delegating turn's wall clock. Parent-first resolution made
`SANDBOX_LLM_MODEL` unreachable, and a shared router/planner model moved a
48-token classifier onto the strong model.

**Don't:** trust a span's `reasoning_effort` unless it is read off
`model_kwargs`; the sub-agent's reported `None` while running at `low`.

<a id="agt-045"></a>

## AGT-045 — Model families lock on first use; reasoning remains selectable

**Applies to:** `model_profiles.py`, `chat_models.ModelSpec`,
`ChatTurnCommand.resolved_model_profile`, `ChatInterface.tsx`

Admins manage versioned model profiles. A `chat:use` holder picks a profile and
one of its admin-configured reasoning levels (default `low`/`medium`/`high`).
The first admitted turn atomically locks the profile on the session; the level
stays selectable. Admission snapshots the pair, expanded into primary and
economy specs for every stage, into each turn; call sites choose only the stage
and whether the run is degraded, and a missing stage is invalid, never an
environment fallback. Schedules and `agent_chat` snapshot before dispatch
(WF-010). A deleted or disabled choice never falls through to another profile.

A profile has one base model that every stage inherits unless it overrides the
model, and each stage inherits the user's level or fixes its own. One economy
model and level serve all degradation. Levels come from LiteLLM's vocabulary
(`default` is sent by omitting effort). The run cost ceiling is the lower of the
profile cap and `CHAT_RUN_COST_BUDGET_USD`.

**Why:** a family change cannot reuse the prior model's cached prefix, so a new
conversation makes that cost explicit; effort changes keep the family.
Snapshotting at admission keeps edits from changing a running turn or its
distributed workers. One user level cannot flatten a profile: transcription
stages lose answer to thinking while planner and worker may gain (AGT-019), and
classifiers (router, verifier) should not move to an expensive model on request.

**No built-in profiles are seeded** — unmeasured combinations would pose as safe
cost presets. Without profiles chat uses the environment; the first enabled
profile becomes the default, and then exactly one enabled default exists. Web and
worker accept an enabled default in place of `CHAT_LLM_MODEL` at startup.

<a id="agt-046"></a>

## AGT-046 — Seeded model profiles match by name and select the default first

**Applies to:** `ReportingConfig.model_profiles`, `seizu seed`, `seizu export`

YAML keys are local handles; seed matches profiles by exact name (the API's
unique value), and export keeps an existing key or derives one. The declared
default is reconciled first, and profiles precede the rest of the seed.

**Why:** server-generated ids would make configuration deployment-specific.
Moving the default away first violates the exactly-one-enabled-default
invariant; selecting the target first transfers it atomically. Seeding profiles
first gives later resources a stable catalog to reference.
