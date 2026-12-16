# Chat agent: orchestration (`AGT`)

How a turn is planned, dispatched, retried and answered: the plan graph,
fan-out, step results and synthesis. Part of the
[chat agent log](../chat-agent.md); IDs are shared across its files.

Primary code: `reporting/services/chat_orchestrator.py`,
`reporting/temporal_workflows/chat_step_fanout.py`,
`reporting/services/chat_step_worker.py`. Measure plan shape with
`scripts/plan_probe.py`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [AGT-009](#agt-009) | Answer-only plan steps require complete evidence |
| [AGT-011](#agt-011) | An unfinished plan is discarded unless the next turn resumes it |
| [AGT-012](#agt-012) | Running out of budget must not delete what the run already found |
| [AGT-013](#agt-013) | A retry carries what the attempt fetched, not only what it wrote |
| [AGT-014](#agt-014) | A step that made calls never reports nothing, and neither does a run |
| [AGT-015](#agt-015) | What a retry is told, and what it is then judged on |
| [AGT-016](#agt-016) | The planner does not supply identifiers the request did not |
| [AGT-018](#agt-018) | A plan's independent steps are Temporal activities, not coroutines |
| [AGT-020](#agt-020) | The plan is a validated DAG, and an invalid one is replanned once |
| [AGT-023](#agt-023) | A step maps over what an earlier step discovered |
| [AGT-027](#agt-027) | Fan out over divergent work, and seed what a batch will all want |
| [AGT-032](#agt-032) | Every attempt records its trace, not only the ones cut short |
| [AGT-034](#agt-034) | What the planner is told about capabilities, and what it is not |
| [AGT-035](#agt-035) | The planner believed two false things about its own system |
| [AGT-037](#agt-037) | The answer is written once, from output that keeps its conclusion |
<!-- /decision-index -->

<a id="agt-009"></a>

## AGT-009 — Answer-only plan steps require complete evidence

**Applies to:** `chat_orchestrator._PLANNER_PROMPT`

An answer-only step is valid only when facts already established satisfy its
success criteria; a prior answer mentioning the subject is not evidence for a
missing property. A request to determine, verify, investigate, cross-check or
trace something with an evidence gap must gather the evidence (a graph tool for
a bounded lookup, `sandbox__delegate` for iterative exploration) or say the
determination cannot be made. Never manufacture tool activity for display.

**Why:** asked which previously ranked CVEs were internet-accessible, the
planner made both steps answer-only though the prior result had no deployment
or network data, recorded the gap as an assumption, and stated an
accessibility conclusion with no action call.

<a id="agt-011"></a>

## AGT-011 — An unfinished plan is discarded unless the next turn resumes it

**Applies to:** `chat_orchestrator.router_node`, `_forced_route`,
`_abandoned_plan_reset`, `reporting/temporal_workflows/activities.finalize_chat_turn`

`plan`/`step_results` survive in the checkpoint and only `synthesizer_node`
clears them, so a plan may outlive its turn in exactly one case: a
`confirmation_pause` followed by a marked approval or continue-the-answer
message. `router_node`, the single entry point, clears an unfinished plan for
any other turn, and `_forced_route` pins only a genuine resume to the
orchestrated path.

**Why:** a user stopped an investigation of one repository and asked about
another; the cancelled run's last checkpoint left steps pending, and the next
turn resumed the *abandoned* repository. Any turn not reaching synthesis (crash,
timeout) left the same hole; one rule at the entry covers all of them.

**A cancellation is recorded as one, whichever writer wins.** The workflow's
fallback `finalize_chat_turn` usually beats the activity by a second or two and
used to write `failed`; it now reads `cancel_requested`, set before either runs.

<a id="agt-012"></a>

## AGT-012 — Running out of budget must not delete what the run already found

**Applies to:** `chat_orchestrator._dispatch_batch` (the degraded/finalizing
sweeps), `_budget_stop_result`, `_step_evidence`, `_rendered_step_status`

When finalization marks unfinished steps `skipped`, it **annotates** each
existing result rather than replacing it, and a step with retained findings is
never *labelled* skipped (`skipped` is a routing status; as a label it tells the
reader to discount real evidence). Identical tool results are charged once
against the evidence budget.

**Why:** a CVE-exploitability run made 33 calls (25 distinct) over 302,679
input tokens and answered "the step was skipped and produced no output". The
worker was cut before writing its summary, the verifier failed it, and the
sweep's stub overwrote its `tool_details` — `step_results` went 110,930 bytes →
390 bytes. Replayed through the fix, the synthesizer gets 12.5k characters of
evidence.

**Don't:** treat "the budget ended the run" as "the run found nothing". The
status is `budget_exhausted`, and the answer is the partial one the evidence
supports, with the limit stated.

<a id="agt-013"></a>

## AGT-013 — A retry carries what the attempt fetched, not only what it wrote

**Applies to:** `chat_orchestrator._prepare_retries`, `_worker_user_message`

A failed step's retry resumes from `partial_output` if the worker wrote one,
else from a bounded digest of its calls and results. `_persist_step_record` also
writes the whole trace to a file in the sandbox and records a receipt (SBX-008)
— best-effort, and only into a sandbox already open.

**Why:** a worker cut at its ceiling never writes a partial summary, which is
exactly what fails verification and causes the retry, so carrying only
`partial_output` never fired (`output=0, partial_output=0, budget_capped=True`;
the retry re-read the same files). `tool_details` records delegations, not the
sub-agent's calls, so for delegating steps the sandbox's own carry does the work
(the observed retry repeated 13 of 99 calls).

<a id="agt-014"></a>

## AGT-014 — A step that made calls never reports nothing, and neither does a run

**Applies to:** the summary pass in `chat_orchestrator._run_worker_step`,
`synthesizer_node`, `chat_context.max_output_tokens`

**Step:** if the summary pass returns no text, a narrower retry asks only what
was established, what is unfinished and what is unknown. If that is empty too,
the step reports its *state* deterministically — goal, completion condition,
calls across tools, an explicit "still unknown", then the evidence. A raw dump
is not a report: an absent finding reads as a negative one.

**Run:** an empty synthesis is retried once, asking for the answer alone, before
the fallback renders step output.

**Why:** observed on a step with 90 successful calls (`output=0,
partial_output=0`) and on a run whose steps both passed yet opened with "could
not produce a final summary". A reasoning model can spend its whole allowance
thinking (AGT-019), so allowances come from `max_output_tokens` (the model's own
ceiling, clamped) — the synthesizer's 2,048 concision cap produced blank answers;
length is the prompt's job. The fallback is the load-bearing half: it does not
need to know why the model went quiet.

<a id="agt-015"></a>

## AGT-015 — What a retry is told, and what it is then judged on

**Applies to:** `_worker_user_message` (the resume block), the required-action
guard in `_run_worker_step`, `_dependency_context`, the verifier prompt in
`_verify_step`

From one run where a correct, cited first attempt was retried three times until
the budget ran out:

- **A "cannot be determined" that names its missing evidence is a finding**, for part of a result as well as the whole (AGT-009). Silently unaddressed or over-asserted items still fail.
- **A rejected attempt is told it was rejected.** A resume block that said "ran out of budget … do not re-gather" led a rejected worker to skip the work the rejection asked for.
- **A step's contract is satisfied once.** `required_action` is remembered on the step, so a retry is not failed for a contract an earlier attempt met. A first attempt that skips it still fails.
- **Dependencies get a budgeted share** (`CHAT_ORCHESTRATOR_DEPENDENCY_CONTEXT_MAX_CHARS`, split across them), and a slice says it is one. A fixed 2,000-character cut truncated a 19-finding list, and the step was failed for incomplete coverage it could not see.

<a id="agt-016"></a>

## AGT-016 — The planner does not supply identifiers the request did not

**Applies to:** `_PLANNER_PROMPT`, the `repo_cve_reachability` skill

A step must not name a repository, organization, account or host the request
did not give. A bare name stays bare and is resolved against the graph at
execution time. The skill repeats the guard where calls are made: it prefers
the repository the findings step resolved, says so, and refuses one the graph
has no record of.

**Why:** asked about "the confidant repository", the planner wrote
`lyft/confidant` from its own knowledge. The verifier then failed the step that
correctly resolved `mappedsky/confidant`, and the reachability step sent **all
100 GitHub reads** to the unrelated public repository — confident, cited,
wrong-target verdicts, worse than nothing.

<a id="agt-018"></a>

## AGT-018 — A plan's independent steps are Temporal activities, not coroutines

**Applies to:** `reporting/temporal_workflows/chat_step_fanout.py`,
`reporting/services/chat_step_worker.py`,
`chat_orchestrator._dispatch_batch_distributed` / `_distribution_eligible` /
`_grant_for`, `chat_budget.grant_ledger` / `BudgetController.absorb`,
`report_store.append_chat_turn_events`, `chat_turn_payloads`;
`CHAT_ORCHESTRATOR_DISTRIBUTED_*`, `TEMPORAL_MAX_CONCURRENT_ACTIVITIES`

The turn is one activity; each dispatch batch goes to a
`seizu_chat_step_fanout` workflow that runs one `run_chat_worker_step` activity
per step.

**Why not `asyncio.gather`:** no wall-clock gain on one worker, but a step
becomes a scheduled unit — placed across the fleet, with its own timeout,
failing alone, separately visible and cancellable. The motivating shape is one
large, independent step per CVE, where one process is the bottleneck and one
crash is the whole answer.

**Only the middle is distributed.** Routing, planning, verification and
synthesis are sequential and share context; synthesis stays the single writer of
the answer. **Headless runs are never distributed** (no turn log, no turn-derived
workflow); an empty `turn_id` in `build_turn_config` is the switch.

- **The store allocates `seq`.** `append_chat_turn_events` locks the turn row and returns the number it assigned. With several producers, caller-chosen numbers collide or leave a gap, and the reader truncates at the first gap (AGT-008). The coordinator's closing flush is still last, keeping `last_seq` honest. **Don't** restore caller-chosen numbers for idempotency: nothing retries (`maximum_attempts=1` throughout), and a batch's workflow id derives from turn, retry cycle and step ids.
- **Budgets are granted before the fan-out.** A remote step cannot reserve against the in-process `BudgetController`, so each gets a disjoint **grant** summing to no more than what is left, runs on its own `grant_ledger`, and is `absorb`ed back. A grant is a **hard cut** — it cannot borrow an idle sibling's budget (AGT-017) — though it keeps the finalization reserve so a capped step can still report (AGT-012). **Don't** grant one step the whole remainder: its siblings are running too (AGT-025).
- **Large results travel by reference.** Over `CHAT_ORCHESTRATOR_DISTRIBUTED_INLINE_MAX_BYTES`, a result goes to `chat_turn_payloads`, keyed in the turn so the expiry sweep collects it, rather than being copied into workflow history twice. Truncating is not an option: the trace is what synthesis and retries use (AGT-013, AGT-014).
- **Inputs are explicit and versioned.** Everything a step read ambiently is a field on `ChatWorkerStepInvocation`; a worker refuses a newer version than it understands.
- **Identity is rebuilt worker-side and intersected, never carried** (AGT-006, AGT-008), and the worker re-checks the turn still runs and owns its thread. Tools go through the same `mcp_runtime` path, so AGT-001 and AGT-002 hold unchanged.
- **Concurrency is bounded twice:** `CHAT_ORCHESTRATOR_MAX_PARALLEL` per turn, `TEMPORAL_MAX_CONCURRENT_ACTIVITIES` per cluster (Temporal queues overflow).
- **Fall back only before anything is scheduled.** `_FanoutUnavailable` (no client, start failed) runs the batch in-process; any later failure propagates, since a local rerun would pay twice and repeat side effects. A step the fan-out could not produce is a recorded error for the verifier, never a missing step.

<a id="agt-020"></a>

## AGT-020 — The plan is a validated DAG, and an invalid one is replanned once

**Applies to:** `chat_orchestrator._Plan` / `_PlannedStep`, `_plan_problems`,
`_init_plan`, `_truncate_plan`, `_replan_invalid_graph`,
`_fail_unreachable_steps`, `_remaining_waves` / `_budget_divisor`;
`CHAT_ORCHESTRATOR_MAX_STEPS`, `CHAT_ORCHESTRATOR_MAX_PARALLEL`

`depends_on` is a DAG's edge set. The contract — unique non-empty ids, edges to
other steps in the plan, no self-edges or cycles, nothing waiting on one — is
stated in the planner's **schema** (field description and `_Plan` docstring,
sent as JSON Schema) and prompt, and checked on the way in.

**Why:** a cycle (`s1 -> s2 -> s1`) left no step runnable, so the router went
straight to synthesis and the turn answered confidently from **zero** evidence
with no error — the same class as the planner fallback in AGT-019.

- **Reject and replan once, then repair.** Repair is not neutral (cutting a cycle invents an order; dropping an edge starves a step of its input), so the planner is shown its graph and problems once — a second paid call, and a model that fails when shown its error will not succeed on the fourth try. If still invalid, `_init_plan` forces a DAG: dangling and self edges dropped, duplicate ids renamed (not dropped), cycles cut at their earliest member. The single-step fallback is only for a planner that returned nothing usable.
- **Truncation is ours, so it is repaired, not replanned:** `_truncate_plan` removes the edges `MAX_STEPS` orphans.
- **An invalid plan never looks like a valid empty one.** Diagnostics go to `run_errors` and the plan detail; `_fail_unreachable_steps` fails a step that can never run instead of leaving it pending.
- **Budget slicing keys on depth.** Dividing by outstanding steps starves a lone bottleneck step while five wait behind it. `_budget_divisor` is `remaining waves × width in flight` — identical for a chain or a flat batch, different only where the graph has depth.
- **`MAX_PARALLEL` is 8, matching `MAX_EXPANSION`.** At 3, a stage of four expanded children ran as two sequential batches (~10 extra minutes); tokens no longer shrink with width now that cost is the shared dimension (AGT-025).

**Measured** (`deepseek-v4-pro`): a chained request planned 5–6 steps one wave
wide (3 samples); a request with independent parts planned 4–5 steps three wide
(2 samples). No invalid graphs, so the replan path is free on the normal case.

<a id="agt-023"></a>

## AGT-023 — A step maps over what an earlier step discovered

**Applies to:** `chat_orchestrator._PlannedStep.map_over`, `_MapItems`,
`_expand_mapped_steps`, `_child_step_id`, `_dependency_satisfied`,
`_runnable_steps`, `_step_contract`; `CHAT_ORCHESTRATOR_MAX_EXPANSION`

A step may declare `map_over: <dependency id>`. When that dependency passes, the
dispatcher extracts items from its output and replaces the step with one child
per item; the parent becomes `expanded` and never runs. Children are ordinary
steps, so the ready set, fan-out (AGT-018) and retries carry them unchanged.

**Why:** the planner runs before anything executes, so it can only fan out over
items the request names. "Investigate these four CVEs" planned **4 wide**; "find
the four highest-severity CVEs, then investigate each" planned **1 step**, which
rendered a skill five times and made 57 sequential calls.

- **Child ids derive from the item** (slug + digest, `_child_step_id`), never position: the fan-out's idempotency key is built from step ids.
- **Budget re-allocates itself.** `_budget_divisor` is recomputed from the live plan, and `expanded` is excluded from outstanding work, from terminal status and from synthesis context.
- **Bounded where items arrive:** `CHAT_ORCHESTRATOR_MAX_EXPANSION` (8; `0` disables), after de-duplication, with the cut recorded in `run_errors`.
- **No items or a failed extraction** clears `map_over` and the step runs as written, rather than silently disappearing.
- **Dependents wait for every child** (`_dependency_satisfied`), since the parent never passes.
- **Each child carries its item, not the collection:** its goal, contract and `success_criteria` are rewritten for the item, and it drops the edge it was mapped over. Unrewritten criteria failed every child for "not covering all four".
- **Retries are per child**; the parent is never re-expanded. A half-expanded plan is just an unfinished plan (AGT-011).
- **Mapping over an expanded step chains 1:1**: its children are the items (no extraction call), each depending on its own counterpart, so `s3-for-X` starts when `s2-for-X` passes.

**Measured:** the discovery-shaped request now expands to four wide, with
`s3` children starting while `s2` siblings still run. A full three-stage
expansion (15 steps) took 22 minutes, 274 calls and $0.18 with
`deepseek-v4-flash` at `low` effort on per-step stages; with the reasoning
model everywhere and `MAX_PARALLEL=3` it did not finish in 42 minutes. Put the
per-step stages on a fast model — expansion multiplies them. Expansion is why
the call ceiling became derived (AGT-024): a run ended on it at 28% of its cost
budget.

**Not done:** a general map/reduce planner. A reduce is an ordinary step
depending on the expanded one.

<a id="agt-027"></a>

## AGT-027 — Fan out over divergent work, and seed what a batch will all want

**Applies to:** `_PLANNER_PROMPT`, `_PlannedStep.map_over` / `map_reason`,
`chat_orchestrator._seed_shared_schema`, `_dispatch_batch_distributed`;
`mcp_builtins.sandbox_result_dir`

The planner is given a test, not a preference: the same call with a different
argument is one step fetching everything; per-item tools or decisions are a
mapped step. `map_over` requires `map_reason`, which rides the `chat expand
step` span.

**Why:** mapping "find repositories carrying this CVE" over eight CVEs (one
Cypher `IN` query) took **70 of 80 LLM calls and 219,049 of 297,017 tokens and
returned nothing**. After the change the same request planned two steps (0 of 3
samples fanned out): 263s, 18 calls, $0.020 against 433s, 80 calls, $0.044, with
a better answer. A three-CVE reachability request still fanned out (2 of 3),
correctly.

**Seed the schema before a batch.** Steps in a batch start together, so a
receipt one writes reaches siblings only after the batch returns; eight children
each spent two of their four calls fetching the same 52,846-byte schema.
`_seed_shared_schema` fetches it once before a distributed batch of two or more,
writes it under `sandbox_result_dir()` and records the receipt — after the
sandbox is open and **before the ledger is serialized for the workers**. It
skips lone steps, never opens a sandbox SBX-015 didn't, reuses the file within
the turn, requires `query:execute`, and only warns on failure.

**Don't:** carry a dependency's files to its dependents instead. That was built,
measured and reverted: `EpisodeLog.recall` and `session_digest` already do it
(SBX-008), and the copy ignored `sandbox_id`. Seed nothing else without the same
case: the schema is universal, identical for all, and the largest graph result.

<a id="agt-032"></a>

## AGT-032 — Every attempt records its trace, not only the ones cut short

**Applies to:** `chat_orchestrator._run_worker_step` (the `_persist_step_record`
branch), `_prepare_retries`, `_RETRY_EVIDENCE_MAX_CHARS`

The trace file of AGT-013 is written whenever an attempt made calls, not only
when it ended on budget or error.

**Why:** the commonest retry is a *finished* step failed by the verifier, and it
wrote no file. A seven-CVE assessment (396s) was rejected, its retry got a
4,000-character excerpt cut just before the per-CVE detail, re-derived it in
307s (only 23% cheaper) and passed with the same seven — 26% of the turn. The
cost is one small sandbox write per step.

<a id="agt-034"></a>

## AGT-034 — What the planner is told about capabilities, and what it is not

**Applies to:** `chat_graph.build_capability_context(for_planner=)`,
`_PLANNER_CAPABILITY_HEADER`, `_format_skills(with_tools=)`,
`_skill_required_tool_names`; `chat_orchestrator.planner_node`

The planner has **no tool-calling**; it names capabilities and the worker
renders them. So its capability header describes the catalogue as **names steps
may use**, not the executing agent's "call that skill now", and each skill
listing carries its `tools_required` names.

**Why:** an instruction that cannot be followed is a defect (the planner's
thinking: *"as planner, if task matches trigger, call skill now… But the output
expected is a plan"*). Removing it did **not** reduce planner thinking (median
22,810 → 24,262 chars, 4 samples each, wide ranges) — recorded so nobody
re-tests that. The tool names fixed a real failure: a step was given success
criteria no tool in its skill could satisfy and failed three times (AGT-032).
**Names, not descriptions:** 1,847 characters against ~6,300–6,700 with
descriptions (75 mentions, 49 tools), and the names carry the mapping. The
planner's listing only; the executing agent's context is SBX-003's.

**Not done: an interactive planner** (letting it `load_seizu_skill`). Probed:
median 87s and 16,150 reasoning characters against ~23,000 non-interactive, with
overlapping ranges — suggestive, not established. Judging it needs the real
structured path, since plan validity is the metric. "Two or three calls at
planner latency" is **not** a valid objection: that latency is largely the
speculation loading removes.

<a id="agt-035"></a>

## AGT-035 — The planner believed two false things about its own system

**Applies to:** `mcp_builtins/sandbox.py::_delegate_description`, `_PLANNER_PROMPT`

Read off the planner's reasoning (AGT-033):

- **"All graph tools are only accessible via skills."** Every delegation is bound `SANDBOX_CORE_TOOLS` (SBX-003), but the description never said so. It now names them, **built from the setting** so it cannot drift.
- **"It can likely run one skill only?"** Every skill is a tool on every worker. Believing otherwise adds a dependent step, which costs a dispatch wave. The prompt now says so, with that consequence.

**Measured: no detectable change in plan shape** (chained 1 of 3 before, 1 of 4
after; 3–5 waves either way). Both stand because they are true; recorded so the
shape hypothesis is not re-tested.

<a id="agt-037"></a>

## AGT-037 — The answer is written once, from output that keeps its conclusion

**Applies to:** `chat_orchestrator._keep_ends`,
`CHAT_ORCHESTRATOR_SYNTHESIS_STEP_MAX_CHARS`, `_closing_summary_ids`,
`_init_plan`, `_PLANNER_PROMPT`

- **Keep the ends.** A step's verdict is at its end, and a 4,000-character front cut removed it (of three reachability outputs at 3,414, 4,383 and 2,772 characters, only the longest lost its conclusion). `_keep_ends` keeps both ends, weighted to the tail. The named bound only stops one step crowding the others; the real limit is fitting the request to the window (CTX-001). `…_SYNTHESIS_EVIDENCE_MAX_CHARS` is different: it bounds the tool trace shown for steps with *no* output.
- **No closing summary step.** The synthesizer already writes from every step, so a final `answer` step summarized twice, lost detail and cost a worker and verifier call. Told not to, the planner still did it in 3 of 4 samples, so `_closing_summary_ids` drops an `answer` step that depends on others and that nothing depends on. Mid-plan decisions and single-answer-step plans are kept. The prompt rule stays to explain why; the code makes it hold.
