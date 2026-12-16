# Chat agent: turns and runs (`AGT`)

How a chat turn is admitted, delivered and stored, and how unattended runs
(headless, scheduled, the query console's generator) differ from it. Part of the
[chat agent log](../chat-agent.md); IDs are shared across its files.

Primary code: `reporting/services/chat_turns.py`,
`reporting/temporal_workflows/chat_turn.py`, `reporting/routes/chat.py`,
`reporting/services/headless_chat.py`, `reporting/services/agent_run.py`,
`reporting/services/chat_messages.py`, `src/api/chatTransport.ts`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [AGT-003](#agt-003) | Message tags exclude messages from context without deleting them |
| [AGT-004](#agt-004) | Thread ids are namespaced server-side |
| [AGT-006](#agt-006) | Headless runs execute as the schedule's creator, with permission-based bypass |
| [AGT-007](#agt-007) | Scheduled chats run on Temporal, and their sessions are not chat sessions |
| [AGT-008](#agt-008) | An interactive turn is detached from the connection watching it |
| [AGT-044](#agt-044) | Thinking is streamed as a detail, and filed by the phase that produced it |
| [AGT-058](#agt-058) | Console query generation is one model call, not a headless chat turn |
<!-- /decision-index -->

<a id="agt-003"></a>

## AGT-003 — Message tags exclude messages from context without deleting them

**Applies to:** `reporting/services/chat_messages.py`

`MessageTag` values live in `additional_kwargs["seizu_tags"]`, which round-trips
through the checkpoint serializer. `load_thread_messages` drops `EPHEMERAL` at
the read boundary; broken assistant outputs are tagged `BROKEN` and filtered
from future model context.

**Why:** a failed turn must not poison retries, but the message still has to
exist for history and debugging. Reach for a tag rather than a bespoke filter.

<a id="agt-004"></a>

## AGT-004 — Thread ids are namespaced server-side

**Applies to:** `chat_graph.namespaced_thread_id`

`user:{user_id}:thread:{client_thread_id}`.

**Why:** clients supply the thread id, so without namespacing one user can reach
another's thread. Checkpoints, the sandbox resume id and session memory all
inherit this isolation, which is what makes them safe to persist.

<a id="agt-006"></a>

## AGT-006 — Headless runs execute as the schedule's creator, with permission-based bypass

**Applies to:** `reporting/authnz/headless.py`, `reporting/services/agent_run.py`

`resolve_stored_user()` rebuilds the creator's permissions from the last role
claim seen on an authenticated request (`User.role`). Archived users hard-stop.

Confirmation bypass requires `chat:bypass_permissions` (Editor+), re-checked by
`call_tool_for_chat(bypass_confirmations=True)` and AUDIT-logged per bypassed
execution. Without it a headless run keeps the normal confirmation flow, so
mutating tools fail closed. Creator RBAC and `chat_safe_only` always apply. The
same permission gates the chat UI's "Bypass confirmations" toggle (403 without
it, default off). Headless turns get `_HEADLESS_PROMPT_ADDENDUM`: nobody can
answer, so don't ask for confirmation, follow the skills, and summarize blocks
instead of retrying.

**Don't:** weaken any of this without explicit sign-off. A headless run is an
unattended agent holding a real user's permissions.

<a id="agt-007"></a>

## AGT-007 — Scheduled chats run on Temporal, and their sessions are not chat sessions

**Applies to:** `reporting/services/chat_schedules.py`,
`reporting/temporal_workflows/scheduled_chat.py`

Run sessions carry `origin="scheduled"` and `scheduled_chat_id`, are excluded
from `list_chat_sessions`, and admitting a turn on one is rejected (403).

**Why the rejection:** a scheduled run's transcript records what an unattended
agent did; continuing it interactively would blur which turns were unattended.

Schedules are owner-scoped (404 otherwise); `chat:schedule:read_all` unlocks
*viewing* all of them, never mutating. Overlap is `SKIP` with no mutex, and runs
use `maximum_attempts=1`. Disabling **pauses** the Schedule. Monthly specs
over-fire on days 28–31 and `load_scheduled_chat` drops non-matching firings
via `schedule_due`. A manual run is keyed on `run_requested_at`, so a recovering
reconcile pass is idempotent.

<a id="agt-008"></a>

## AGT-008 — An interactive turn is detached from the connection watching it

**Applies to:** `reporting/services/chat_turns.py`,
`reporting/temporal_workflows/chat_turn.py`, `reporting/routes/chat.py`,
`reporting/services/report_store` (chat turn log), `src/api/chatTransport.ts`

A turn is a **Temporal workflow** writing an append-only log of stream parts; a
request is a **reader** tailing it. They share only a turn id, so a client can
disconnect and reattach.

**Why:** when the turn ran inside the `StreamingResponse`, two structural
failures followed. Gunicorn's worker watchdog (30s default under
`UvicornWorker`) `SIGABRT`ed a blocked loop mid-response, so the client got a
**truncated body rather than an error** (`IncompleteRead` after ~470 bytes, seen
three times under the harness). And Starlette cancels the generator on
`http.disconnect`, so closing the tab destroyed minutes of work. Only detaching
the turn fixes the second and survives a web-worker restart. The watchdog now
follows `API_REQUEST_TIMEOUT` (60s); a healthy worker keeps notifying Gunicorn
during a long stream, so chat duration does not set it.

### Temporal, not a detached task

`CHAT_ENABLED` implies a reachable Temporal server. A detached `asyncio.Task`
was built first: having no identity, it needed a hand-built lease, registry,
crash detection, pre-start finalizer and cancel guard, and a `seizu` restart
still ended every turn. A workflow is addressable by a name derived from the
turn id (`workflow_id_for`) and always reaches an end. Compose starts the web
service after Temporal's health check, not the worker's: Temporal queues an
admitted workflow until a worker polls.

**Don't:** add a retry policy. `maximum_attempts=1`, as in AGT-007: a turn is
expensive and not idempotent, and a retry re-bills it and appends a second
answer to the same log.

**Two paths reach a terminal state.** The activity finalizes its own turn,
including under cancellation; the workflow finalizes only when the activity
never could (died with its worker, timed out). A turn therefore cannot sit at
`running` forever, which is what readers wait on and what holds the thread.
Cancellation does reach the workflow's `except Exception`: `execute_activity`
raises `ActivityError`, not `asyncio.CancelledError`, whether the activity is
running or still scheduled. `chat_turn_test.py` pins both.

**Identity is intersected, never unioned.** The live `CurrentUser` is not
serializable, so the activity rebuilds it with `resolve_stored_user` (AGT-006)
and intersects it with the permission cap stored at admission — the stored role
can be staler *or broader* than the live token.

### Admission

`POST /chat/threads/{thread_id}/turns` returns a `turn_id` before anything
streams; `GET /chat/turns/{turn_id}/stream` reads it.

**Why a separate request:** folded into the head of the stream, every command
about a turn named a resource that might not exist yet. That needed a second
identity (`client_token`), a cancel route accepting either name, a stop that
created an already-canceled turn to claim the token, and a uniqueness
constraint to settle that race — all gone once admission answers first. If a
command here is hard to express, check whether the resource it names exists yet
before adding a mechanism.

- **Idempotent:** a required `idempotency_key` resolves a repeat to the turn already made. The client mints one per logical send and reuses it for ambiguous retries.
- **The admitted command is immutable.** The turn stores the message, continuation/confirmation fields, bypass flag, permission cap and timeout; every handoff or repair dispatches that, and a retrying request is only a lookup.
- **An outcome, not an exception:** `created` / `existing` / `busy` / `retired` / `expired`, decided by re-reading the store rather than inferred from which constraint rejected the write.
- **A store failure is a 503, never an assumption** — we cannot tell whether the conversation is being torn down.
- **Admission and the session touch are one write** (the turn's half of the SBX-011 retirement handshake, inside `admit_chat_turn`). Touching first left a window where a delete could claim the session and cascade before the turn was created.

**Don't:** enforce one-running-turn with a read above the insert. Under
read-committed two requests both see none and both commit. The store enforces
it with a partial unique index (`status = 'running'`).

**The handoff is repairable because the store commits first.** A failure
between writing the turn and starting the workflow leaves a running turn with no
producer, so `start_turn` ensures the workflow for `existing` as well as
`created`, treating `WorkflowAlreadyStartedError` as success. **Don't** ensure it
unconditionally: guard on `status == "running"`, and keep `REJECT_DUPLICATE`.
A repeat can arrive after the turn finished, the status check is a read followed
by an act, and under `ALLOW_DUPLICATE` a closed workflow's id is free again — so
the repair would run the finished turn a second time into the same log.

**The workflow is bounded by what is left of the claim.** The claim is an
instant fixed at admission; a duration restarts whenever the workflow is
created, so a late repair could outlive a claim a successor already took.
`chat_turn_execution_bound_seconds` returns the remainder of `expires_at`, minus
a cancellation buffer (cancellation only reaches the activity on its next
heartbeat). It uses `execution_timeout`, which includes queue time, unlike
`start_to_close_timeout`. Too little left means the turn is closed as `expired`
(admission outcome `expired` → 503 with `X-Seizu-Chat-Admission: expired`), and
the transport retries once under a **fresh** key, since the old one is spent.
The bound and the lease come from one helper (the bound adds half the margin),
and a test asserts bound < lease; a hard-coded `timeout + 60` held only for the
settings the test ran under. The activity also re-checks it is still the active,
unexpired, running turn before producing.

### The event log

- **The producer renders; the reader only replays.** The log holds the exact JSON sent live, so delivery and replay are byte-identical. `message_id`/`text_id` live on the turn record so a replay rebuilds the same message instead of reading as a second one.
- **A reader stops on a terminal status *and* a cursor at `last_seq`.** Status alone races the final batches and cuts the answer mid-sentence, so `finish_chat_turn` takes `last_seq` explicitly.
- **Don't** advance a cursor past a gap in `seq`: a poll can return 5 and 7 without 6, and taking the gap loses 6 permanently. The store truncates a page at the first gap.
- **Only the stream route is exempt from the request timeout**, matched on its path shape; exempting `/turns/` would drop the deadline from admission and cancellation.

### Stopping and deleting

`POST /chat/turns/{turn_id}/cancel` **only marks**: it sets a flag (reaching a
turn on a worker that never saw the request) and cancels the workflow
(interrupting a turn blocked mid-call). The turn reads the flag on its
heartbeat. **Don't** check only between chunks — a turn is most often stopped
while blocked on a slow call, where no chunk arrives and the call's side effects
would happen anyway.

**Stop names the turn, not the thread**: a delayed stop must not kill a
successor. After a reload the client finds the id at
`GET /chat/threads/{thread_id}/turns/active` (204 when idle).

**Deleting closes, then stops, then cascades.** Cancelling alone lets another
tab admit a successor before the cascade, so deletion takes the reaper's claim
(`claim_chat_session_for_retirement`, SBX-011), which makes admission fail
atomically. The record is deleted **last**, by the reaper's
`delete_session_state`, so a failed cleanup stays findable and retryable. Every
uncertainty — a failed cancel, a lost claim, a turn not stopping in time — is a
503, never a delete.

### Expiry, heartbeats and finishing

`expires_at` on a running turn is a claim on the thread, derived from
`CHAT_TURN_TIMEOUT_SECONDS` plus a margin (`chat_turn_lease_expiry`), **not**
from retention. On finish it is re-stamped with `CHAT_TURN_RETENTION_SECONDS`, a
replay deadline. The lease is fixed, not renewed: with the workflow bounding the
turn, renewal (and its three correctness rules) is unnecessary. Event batches
and their turn row (which carries the idempotency key) are deleted in one
transaction. Expired logs are swept at the end of turns through the
`expires_at` index, not by a scheduler.

**Heartbeat on a timer, never on output.** A turn is quietest when it is slowest,
so heartbeating from the stream loop times out healthy turns — and the fallback
finalizer then frees the thread while the activity is still writing, giving two
producers on one conversation.

**A terminal write is conditional** (`WHERE status = 'running'`): the turn and
the workflow's fallback can both finish it, and the late writer must not replace
a recorded outcome or its `last_seq`. The loser gets the recorded status back,
and `produce_turn` reports the store's status, so workflow result and log agree.

### The client's pending send

Stop is live before admission answers, so the transport keeps one `PendingSend`
per logical message (key, turn id once known, `stopRequested`) and does **not**
give admission the abort signal — the server may already have started the turn.
A stop with no id yet is applied the moment one arrives. Each rule below was a
live defect:

- **One key per logical message**, not per attempt, or a retry admits a second turn.
- **The transport retries ambiguous admissions** (503, dropped connection, its own admission timeout) with that key; a user resend has a new key and is told the thread is busy. A 409 or 404 is a decision and is never retried.
- **"Unknown" is not "failed".** An all-ambiguous send keeps its key (`unresolved`). `onFinish` fires for errored sends too, so clearing there strands the turn.
- **Pending state is keyed by thread**, and so is every sibling field (a global `streamingThread` reproduced the bug one field over). Completion is identified by the turn that ended (`clearFinishedTurn(turnId)`, with `turn_id` in the opening frame's metadata), not by the thread on screen. A finished turn stops being pending, or a Stop during the next send cancels the dead one.
- **Unresolved threads are a set**, and recovery renders from that state via `onUnresolvedChange`, not from SDK error state, which resets on thread change. A Retry banner replays the stored body under the stored key through the same admission path as a first send.
- **Reconnect prefers a turn the client already holds** over `/active`, which answers 204 once the turn has finished.
- **A deferred stop reports through a callback**: by then `requestStop` has returned, and a throw would be swallowed as an expected abort. (A later-settled promise deadlocks callers awaiting it.)
- **A refused cancel raises**; the reader stops either way, so an unchecked 4xx/5xx looks like success.

### The first question of a conversation

The chat landing creates a session and asks its question in one gesture, so it
admits the turn itself (`SeizuChatTransport.startTurn`) and lets the page
**reattach** to it. `sendMessage` on a chat keyed to a session created in the
same commit raced the SDK's reattach probe, its message state and the pending
slot, and no `chat_turns` row was ever written. Admitting first keeps everything
a send gets: the key, the 503 retry, expiry recovery, an early stop.

- **The attach is the ordinary reattach.** `resume` is left alone and the turn is already in the pending slot, so `reconnectToStream` finds it without probing. A hand-rolled `resumeStream` from an effect never showed the turn. The question is shown by seeding `useChat({messages})`, read when the thread's `Chat` is constructed — an effect is either too early or overwrites the attach — and the seed stays until the turn finishes, since the SDK may re-read it while reconnecting.
- **A newborn session is not hydrated** until `onFinish`: `applyHistory` replaces the list whenever the fetch is at least as long, which took the answer off screen, and gating the attach on the fetch stalled it. The server has nothing a new session lacks.
- **History projects an admitted, not-yet-checkpointed question** from the turn's command, so a reload during queue delay still shows it.
- **Navigation waits for the session, not the admission.** Admission is requested before anything re-keys but awaited after; the in-flight admission is recorded (`PendingSend.admission`) so a reattach waits on it instead of probing, and `reconnectToStream`'s 204 only clears the slot it asked about. The session is named by the question at creation, saving the auto-title write.
- **Warm dispatch at startup.** The first admission per process took 3.5s (≈3.2s `import litellm`, ≈0.1s Temporal connect) against 30ms after. `chat_turns.warm_chat_dispatch` does both in the lifespan (first admission: 60ms), importing litellm rather than resolving a model (no database reads at boot), and only logs on failure — Temporal being down at boot must not refuse other requests.

### Testing notes

- Concurrency tests need **real connections**: the SQL fixture's `StaticPool` shares one connection, so a broken read-then-write passes. `test_two_concurrent_admissions_cannot_both_win` uses a file-backed engine.
- **Check a new race test fails without the fix.** Several here passed against the broken code.
- `_fake_temporal` runs the activity inline and records starts in a **list**; a dict keyed by workflow id silently hides a second start, the bug worth catching.
- CI's `unit` job blocks network; a locally green suite can be falling through to a real Temporal or Postgres.
- **Drive client behaviour through the user's path.** A test that supplies the value the bug is about cannot see the bug; order actors so the earlier one finishes last.
- **A resumed SSE stream cannot be fed to the AI SDK mid-message**: `text-delta` throws without its `text-start`. Replay from the first frame. No test can catch it, since `processResponseStream` is stubbed.
- Bun applies `jest.mock` at call time, so mocking `ai` cannot change what `SeizuChatTransport` extends; stub the instance method.

<a id="agt-044"></a>

## AGT-044 — Thinking is streamed as a detail, and filed by the phase that produced it

**Applies to:** `_run_llm_tool_turn_inner`, `_reasoning_detail_data`,
`_append_reasoning`, `detail_writer`, `buildDetailTree`

Each model call emits a `thinking` detail **as the reasoning arrives** (paced by
`_REASONING_STREAM_MIN_CHARS` / `_REASONING_STREAM_INTERVAL_SECONDS`, never
re-sent unchanged), filed under the step it belongs to.

**Three things are load-bearing together:**

- *The channel.* Stages that must not ship prose (worker steps, summary passes, post-action turns, the synthesizer) think longest; `detail_writer` lets them emit details without text. A call with a `writer` uses it for both.
- *The section.* The call's existing `phase` (`worker:s2`, `verifier:s2`, `worker_summary:s2`) files the entry; nothing new is threaded through the call graph.
- *The order.* Steps run in parallel (AGT-018), so `buildDetailTree` keys step nodes by `step_id`, never by "the step last seen".

**Keep the tail, not the head** (`_append_reasoning`): a head-truncated body
stops growing at the bound, indistinguishable from a stage that stopped thinking.

**The block is ordinary content at the top of its turn**, in normal flow, height
bounded (`min(300px, 40vh)`), moved only by a click; thinking starts expanded,
tool calls collapsed. A `position: sticky` version had to infer intent from
scroll position and was unpredictable. The pane follows output while the reader
is at the bottom; that position is recorded on scroll, before the next update,
or a large chunk reads as the reader scrolling away.

**Not persisted:** a plan step's thinking is live-only — keeping it would carry
up to 6,000 characters per step through Temporal history. The single-agent path
and the synthesizer persist theirs. **A native structured call has none**
(`with_structured_output` yields no reasoning chunks); don't stream the
structured runnable to get some — it yields parsed objects.

<a id="agt-058"></a>

## AGT-058 — Console query generation is one model call, not a headless chat turn

**Applies to:** `reporting/services/query_generation.py`, `POST /api/v1/query/generate`, `QueryConsole` Ask mode

One structured call (`_invoke_structured_output`) given the schema's names, then
`validate_query`; validator errors or schema warnings get exactly one repair
call carrying them. No session, checkpoint, sandbox or tool. A valid query is
saved to history with the question as `prompt`, and the console runs it **by
history id**.

**Why:** `run_headless_chat` would bring a session to hide from every listing, a
checkpoint, router/planner overhead, tens of seconds of latency, and prose to
extract Cypher from. The validator already reports nonexistent labels,
relationships and properties, so one repair gets most of exploration's benefit.
Running by id yields one history row with the question and no prompt-less
duplicate.

**Don't:** route this through `run_headless_chat` without first hiding headless
sessions everywhere sessions are listed and reaped, or attach the prompt to
whatever runs next (an edited query is the user's own).

**Model choice:** the profile's own `query_console` settings (enabled, model,
offered levels, default), resolved by `model_profiles.resolve_query_console`,
listed by `GET /api/v1/query/generate/options`, and independent of chat's —
chat's levels were too slow for one fast answer and gave no way to keep a
profile out of the console. Stored profiles with the old `query_generation`
stage override are read into `query_console`. **Don't** add it to
`RESOLVED_MODEL_STAGES`: that snapshot is validated as exact, so older snapshots
would fail to load, and an unpriced console model would change chat's token
ceiling (`initial_budget_ledger`). Without profiles, `QUERY_GENERATION_MODEL` and
`QUERY_GENERATION_REASONING_EFFORT` apply.
