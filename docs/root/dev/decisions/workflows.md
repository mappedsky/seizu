# Workflow decisions (`WF`)

Decisions behind the Temporal pipelines, the cartography sync worker, and CVE
dependency remediation. For configuration, see
[built-in workflows](../../install/built-in-workflows.md),
[CVE remediation](../../install/cve-remediation.md) and
[cartography sync](../../install/cartography-sync.md).

Primary code: `reporting/temporal_workflows/`, `cartography_sync/`,
`reporting/services/sandbox_remediation.py`,
`reporting/services/sandbox_agent.py`, `reporting/services/github_checks.py`,
`reporting/services/remediation_tracking.py`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [WF-001](#wf-001) | Workflows are deterministic; all I/O lives in activities |
| [WF-002](#wf-002) | Code-defined workflows are top-level activity types |
| [WF-003](#wf-003) | The cartography registry is the security boundary |
| [WF-004](#wf-004) | One module per subprocess, with a fixed workflow ID as the mutex |
| [WF-005](#wf-005) | Remediation uses two sandboxes so the GitHub token never meets untrusted code |
| [WF-006](#wf-006) | CI watching and PR comments happen worker-side, never in the sandbox |
| [WF-007](#wf-007) | Remediation is enabled by configuration, not by a flag or a permission |
| [WF-008](#wf-008) | The proxy sandbox runs a hash-locked requirement set — partly superseded by WF-011 |
| [WF-009](#wf-009) | Remediation failures name the step they happened in |
| [WF-010](#wf-010) | Headless profile choices resolve in activities before workflow dispatch |
| [WF-011](#wf-011) | The agent's and the proxy's E2B templates are built outside Seizu, and required |
| [WF-012](#wf-012) | Remediation records its forks and PRs, and keeps one open PR per dependency |
| [WF-013](#wf-013) | A remediation PR is rebased only when merging needs it |
| [WF-014](#wf-014) | Moved base branches are found by polling, and a run hands its PR over when its watch ends |
<!-- /decision-index -->

<a id="wf-001"></a>

## WF-001 — Workflows are deterministic; all I/O lives in activities

**Applies to:** `reporting/temporal_workflows/`

Workflow code uses dataclasses and pure helpers from `shared.py` only;
everything touching the world is in `activities.py`, and AI sessions go through
`headless_chat.run_headless_chat`. `ChatStepFanoutWorkflow` only decides which
steps run concurrently; all its work is in the activities it schedules
(AGT-018).

**Why:** Temporal replays workflow code. Non-determinism there is not a bug you
find in testing.

<a id="wf-002"></a>

## WF-002 — Code-defined workflows are top-level activity types

**Applies to:** `WORKFLOW_REGISTRY`, `workflows.normalized_stages`

Each registered workflow is its own activity type, which starts it as an awaited
child workflow. Stored activities using the removed `type: workflow` dispatcher
are migrated on read; new saves reject it.

**Why:** with a dispatcher, the activity type said nothing about what would run,
so neither validation nor the UI could reason about it.

<a id="wf-003"></a>

## WF-003 — The cartography registry is the security boundary

**Applies to:** `cartography_sync/registry.py`

Per-module typed flag allowlists, fixed credential env-var names and paths,
argv-list exec (**never** a shell), and a scrubbed subprocess env. **The activity
re-validates params, re-enforces `CARTOGRAPHY_ENABLED_MODULES` and rebuilds argv
worker-side**, so a forged Temporal payload cannot escape the allowlist.

`cartography_sync` must **not** import `reporting.*` (pydantic settings); it
reads plain env vars. `registry`/`shared` stay stdlib-only. The worker is a
separate image on its own task queue holding only cartography intel
credentials.

<a id="wf-004"></a>

## WF-004 — One module per subprocess, with a fixed workflow ID as the mutex

**Applies to:** `cartography_module` child workflows

Each subprocess runs one `--selected-modules` stage as a child workflow whose
fixed id (`seizu-cartography-module:{module}`) is the per-module mutex; the
pipeline waits up to `CARTOGRAPHY_MODULE_WAIT_SECONDS`.

**Why:** concurrent same-module syncs race on cartography's update tags.
`create-indexes` and `analysis` are ordinary modules users place explicitly;
nothing is injected.

<a id="wf-005"></a>

## WF-005 — Remediation uses two sandboxes so the GitHub token never meets untrusted code

**Applies to:** `reporting/services/sandbox_remediation.py`

*Agent sandbox:* install (no secrets) → clone/branch (token via
`gh auth setup-git`, never on disk or in a URL, **before the agent**) → guard →
agent (**provider credential only**) → extract the change as a base64 diff.
*Fresh push sandbox* (never ran the agent, npm or tests): apply to a clean
clone, commit, push, open the PR.

**Why:** an agent-planted git hook or PATH shadow cannot reach a token that only
exists in a VM that never ran repository code. Per-command env isolation
(`run_bash_streaming(envs=...)`) enforces the split inside each sandbox.

Branches are version-keyed (`seizu/dependency-update/{eco}-{pkg}-{version}`);
which PR a run converges on is decided from the report store (WF-012), not the
branch name. `REMEDIATION_USE_FORK` pushes to a bot-owned fork so the token
needs no write access to targets.

<a id="wf-006"></a>

## WF-006 — CI watching and PR comments happen worker-side, never in the sandbox

**Applies to:** `reporting/services/github_checks.py`

Durable timers and a read-only worker-side client poll CI every
`REMEDIATION_CI_POLL_SECONDS` up to `REMEDIATION_CI_MAX_WAIT_SECONDS` (0
disables), ignoring checks queued past `REMEDIATION_CI_QUEUED_STUCK_SECONDS` and
cancelled/stale runs. Settled failures get up to
`REMEDIATION_CI_FIX_MAX_ATTEMPTS` fix sessions with the same two-sandbox
isolation, fast-forward only (no force, no new PR).

An unrelated failure lets the agent write a PR comment, posted worker-side
through a **fixed sanitized template** (block-quoted, mentions and
slash-commands neutralized, length-capped), **never verbatim**.

**Why:** agent output is untrusted; posted verbatim under the bot's identity,
repository content could drive GitHub automation.

<a id="wf-007"></a>

## WF-007 — Remediation is enabled by configuration, not by a flag or a permission

**Applies to:** `sandbox_remediation`, `SANDBOX_AGENT_*`

A GitHub token plus agent credentials means enabled; there is no enable flag or
per-user permission, since workflows are admin-managed and the creator's
permission is re-checked per run.

**Agent credentials reach untrusted repository code**, so:

- `SANDBOX_AGENT_API_KEY_COMMAND` mints short-lived per-run keys (**recommended**; a static key warns).
- `SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED` runs a LiteLLM proxy in a *third*, private sandbox holding the real key; the agent gets only an ephemeral master key, capped by an in-memory `max_budget` (per-key generation needs a DB we don't run), reached via E2B's traffic-access token header. **The LiteLLM↔CLI wire is unverified** — run `make remediation_smoke SMOKE_PROXY=1` before production.
- On Bedrock none of this applies: credentials are already short-lived and the proxy is refused (SBX-022).

CVE ids are kept out of PRs by prompt only (they are public). Workflow-supplied
repo/branch values are regex-validated and reach scripts only via env. PR review
is the gate.

<a id="wf-008"></a>

## WF-008 — The proxy sandbox runs a hash-locked requirement set — partly superseded by WF-011

The proxy's requirement set is a hash-locked closure, now built into the proxy
image of mappedsky/seizu-e2b-sandbox-image (WF-011); the run-time install, the
lock in this repository and its `make` targets are gone. Still true:

- **Pin the closure, not the top level.** `command -v litellm || pip install 'litellm[proxy]'` broke every run when FastAPI dropped `get_flat_dependant`, which LiteLLM's proxy imports; LiteLLM leaves FastAPI, pydantic, aiohttp, openai and httpx on ranges. This sandbox holds the real provider key, so what runs there should be fixed artifacts, not a resolution.
- **FastAPI's pin is a ceiling.** LiteLLM 1.96.0 allows FastAPI ≥0.136.3 but still imports `get_flat_dependant`, removed in **0.140.7**, so `0.140.6` is the newest that works. Before raising it, check whether a newer LiteLLM dropped that import, and prove the pair by starting the proxy.
- **Check the import before reporting success**; otherwise the CLI dies in a background `nohup` and the run reports a health-check timeout minutes later.
- **A template is used as built**, not verified against a lock: building an image is the operator saying "this is the environment".

<a id="wf-009"></a>

## WF-009 — Remediation failures name the step they happened in

**Applies to:** `sandbox_remediation._run`, `sandbox_agent.PhaseReporter`

A failed run reports `"<step> phase: <detail>"`, falling back to the exception
type when the message is empty.

**Why:** the provider raises a bare "command exited with code 1", often with the
detail on stdout; the step is what an operator needs first. Steps between
commands (sandbox creation, config writes, host/token resolution, patch handoff,
teardown) are named too: `_sandbox()` names a sandbox for its lifetime
(`<name>_teardown` once the body completes), and `credential_proxy` reports its
own steps through `report_phase`. `PhaseTimeout` carries the phase's own bound
(proxy phases run under 600s/240s), not the run-wide deadline.

<a id="wf-010"></a>

## WF-010 — Headless profile choices resolve in activities before workflow dispatch

**Applies to:** `load_scheduled_chat`, `build_code_workflow_input`,
`ScheduledChatDefinition.resolved_model_profile`,
`AgentChatInput.resolved_model_profile`

The activity that loads a scheduled chat or builds an `agent_chat` input
resolves its model profile and puts the complete snapshot in the child
workflow's input; the running activity validates it and passes it on.

**Why:** workflow code cannot read the database (WF-001), and resolving in the
final activity lets catalog edits between dispatch and execution change the run.
The loading activity is the last point to capture it once.

<a id="wf-011"></a>

## WF-011 — The agent's and the proxy's E2B templates are built outside Seizu, and required

**Applies to:** `sandbox_agent.agent_template`, `sandbox_agent.proxy_template`,
`sandbox_agent.agent_config_error`, `sandbox_remediation.run_remediation`,
`SANDBOX_AGENT_E2B_TEMPLATE`, `SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE`,
mappedsky/seizu-e2b-sandbox-image

On E2B cloud, a run's sandboxes come from two required templates built from
images of
[mappedsky/seizu-e2b-sandbox-image](https://github.com/mappedsky/seizu-e2b-sandbox-image)
(the counterpart of the Bedrock images): the agent template (git, gh, Node.js,
uv, the three CLIs) for the agent and push sandboxes, and the proxy template
(hash-locked LiteLLM proxy, curl). Seizu installs nothing at run time. The
repository publishes attested images; its builder turns one, named by digest,
into a template, and operators pin `<name>:<build id>`.

**Why:**

- **The defaults ran unpinned images**: E2B's first-party CLI templates (rebuildable by E2B at any time) and `gh` downloaded per run. Both providers now run pinned images Dependabot watches.
- **The proxy's run-time install was the risky path**: PyPI on every run into the sandbox holding the real key (~33s to serving vs ~12s from a template), with WF-008's machinery existing only to make it safe.
- **A Dockerfile, not an E2B SDK template**, so CI (forks included) builds and checks images without an E2B key; E2B builds only from an attested digest, never a tag.
- **Build ids, not tags**: anyone with the team's API key — Seizu included — can move a tag.
- **The push sandbox uses the agent template**; its isolation is freshness (WF-005), not a smaller image.
- **Removed settings refuse a run** rather than being ignored, since a leftover would mean something else ran.

**Cost:** a self-hosted E2B backend (`SANDBOX_DOMAIN`) ignores templates; the
agent still runs there via a guarded install (`gh` pinned by version and
checksum), but the credential proxy cannot.

**Don't:** reinstall LiteLLM at run time or over a template; default to E2B's
first-party templates; build a template from a tag.

<a id="wf-012"></a>

## WF-012 — Remediation records its forks and PRs, and keeps one open PR per dependency

**Applies to:** `reporting/services/remediation_tracking.py`,
`run_dependency_remediation`, `reconcile_remediation_pull_request`,
`RemediationReconcileWorkflow`, `remediation_forks`,
`remediation_pull_requests`, `remediation_events` (migration `0019`)

Every fork pushed to and PR opened (or found) is recorded, and a run decides
from those rows, refreshed from GitHub, what to do for a (repository, ecosystem,
package):

| Tracked PR for the package | Run |
|----------------------------|-----|
| Open, same or newer version | Skip; converge on it |
| Merged, same or newer version | Skip |
| Closed by someone else, same version | Skip: a maintainer's "no" stands |
| Closed by someone else, other version | Run |
| Open, older version | Run, then close the old PR linking the new one |
| Closed by Seizu (`superseded`, `unneeded`) | Ignored |

The `seizu-remediation-reconcile` Schedule revisits open rows after their run:
it records merges, closes and CI; closes a PR as `unneeded` when the
open-vulnerability query stored on its row returns none for its package; and
resumes CI fixes (WF-006) within the per-PR budget the run and every pass share.

**Why, and what not to undo:**

- **Forking is not idempotent.** `POST /forks` with an `organization` made `omnibot-4` beside an existing fork (five copies in one org, 2026-12-11). Reuse the recorded fork, adopt an unrecorded fork of the target at the expected name, and only then create, recording GitHub's name.
- **A branch name cannot say what superseded what**, and a newer version **replaces** a PR (new PR, old one closed with a link) rather than rewriting a reviewed branch.
- **"Fixed" is asked of the graph.** A run's rows are what its query selected (the seed query: alerts from the last 24 hours), so absence from a run means nothing. Only the open-vulnerability query decides; no row or an error closes nothing.
- **The query is workflow config, stored per row** with its creator: different workflows find vulnerabilities in different places, and the pass outlives the run. It is user Cypher, validated read-only on save and before running.
- **Seizu's own closures are recorded first**, so a refresh never reads them as a maintainer's "no"; a failed close restores the row.
- **Only remediation's own PRs are recorded or written to:** opened by the token's account from a branch on the target or an owned fork (`REMEDIATION_FORK_ORG` or a recorded row), re-checked before the conflict fix's force-push. The guard applies the same rule before skipping, or anyone could stop remediation by opening a PR from the predictable branch name.
- **An unknown PR state fails the run**, and the create push never rewrites a branch a PR uses (empty lease; replace only an orphan branch, at the observed commit). A guard that read a failed lookup as "no PR" plus a `--force` push could rewrite a branch under review.
- **Every reconciliation write re-checks the creator's `workflows:write`**, since a pass acts long after the run.
- **No lookup is truncated** (`decide` reads every row for the package). Passes visit a bounded number of rows, least recently visited first, stamped before GitHub is read, so failing rows can't hog the queue.
- **The opening run owns its CI until its watch ends** (WF-014), or until the PR is older than `REMEDIATION_CI_MAX_WAIT_SECONDS + REMEDIATION_TIMEOUT_SECONDS`.

Seizu closes PRs and never deletes forks or branches (that needs `delete_repo`).
GitHub calls stay worker-side (WF-005), retries converge on one row per
(host, repository, number), and CVE ids live only in these rows.

**Not done:** grouping packages into one PR; a cool-off after a maintainer's
close.

**Don't:** treat `POST /forks` as find-or-create; decide supersession, adoption
or skips from branch names; read a failed PR lookup as "none"; force-push on the
create path; write without re-checking the creator; limit `decide`'s lookup;
close a PR because its package is absent from one run; post agent text in a
lifecycle comment.

<a id="wf-013"></a>

## WF-013 — A remediation PR is rebased only when merging needs it

**Applies to:** `reconcile_remediation_pull_request`,
`run_dependency_conflict_fix`, `sandbox_remediation.run_conflict_fix`,
`github_checks.rebase_pull`, `remediation_pull_requests.rebased_onto_sha` /
`conflict_fix_attempts`

| `mergeable_state` | Action |
|-------------------|--------|
| `dirty` | Conflict fix: rebuild the change on the base, the agent resolves conflicts, one commit replaces the branch (within `REMEDIATION_CONFLICT_FIX_MAX_ATTEMPTS`) |
| `behind` | GitHub rebases it (GraphQL `updatePullRequestBranch`, `REBASE`) when `REMEDIATION_REBASE_WHEN_BEHIND`; a refusal becomes a conflict fix |
| anything else | Nothing |

Per pass: conflict, else CI fix, else `behind` rebase. Each attempt records the
base commit it was made onto and is not retried until the base moves past it.
Fixes count against their budget only once the agent starts.

**Why:**

- **A moved base alone is not a reason**: a rebase reruns CI and rewrites a reviewed branch, and `behind` is reported only when protection requires up-to-date branches.
- **A clean rebase needs no sandbox**: GitHub replays server-side, and `expectedHeadOid` refuses to overwrite a newer push. (REST `update-branch` only merges.)
- **A conflict is rebuilt, not replayed**: `git merge --squash` resolves each conflict once rather than per commit, skips the agent when nothing conflicts, and yields one commit.
- **The push is leased** on the head the conflict was seen on, checked before any sandbox and again in setup.
- **Isolation is WF-005's**: setup only clones, fetches and squash-merges; the agent has no token; a fresh push sandbox rebuilds on the base commit setup reported.
- **Order** — conflicts before CI fixes (a conflicting PR often has no CI), CI fixes before `behind` rebases (on a busy base a PR is always behind, which would starve the fix).
- **The budget counts agent sessions** (`on_agent_start`, before the session): counting at planning let a setup failure spend both an attempt and the base commit, which happened on the first live fix.

**Measured gotchas** (2026-12-11/16): a branch >50 commits behind needs setup's
deepening to find a merge base, and an unsynced fork rejects a shallow push, so
the push phase retries with full history (keeping the lease). E2B runs commands
in a login shell whose `exit` runs `~/.bash_logout`, where the agent image's
`clear_console` fails and replaces the status, so every phase runs in a subshell
(`in_subshell`). `gh pr view <branch>` finds only same-repository heads, so
existing PRs are looked up as `OWNER:BRANCH` (`_PR_LOOKUP`).

**Don't:** rebase a mergeable PR because its base moved; replay commits one by
one; push without the lease; run anything in a token-holding sandbox after the
agent; run a phase script outside `in_subshell`; count an attempt anywhere but
at agent start; look up a PR by bare branch name.

<a id="wf-014"></a>

## WF-014 — Moved base branches are found by polling, and a run hands its PR over when its watch ends

**Applies to:** `plan_remediation_reconcile_pass`, `end_remediation_run_watch`,
`reconcile_remediation_pull_request`, `github_checks.branch_head_sha`,
`remediation_tracking.base_polling`, `remediation_pull_requests.base_sha_seen` /
`run_watch_ended_at`, `REMEDIATION_BASE_POLL_INTERVAL_SECONDS`

The reconcile schedule fires every `REMEDIATION_BASE_POLL_INTERVAL_SECONDS`
(300). Each pass reads every tracked base branch's head (one conditional request
per branch) and visits a PR whose base moved past `base_sha_seen` once its run
has stopped watching, or whose full visit is due
(`REMEDIATION_RECONCILE_INTERVAL_SECONDS`). `base_sha_seen` is recorded only when
`mergeable_state` is not `unknown`, the watch is over, and nothing failed. The
opening run records `run_watch_ended_at`; WF-012's age window covers a run that
died without recording it.

**Why:**

- **A conflict waited up to two hours** (`mappedsky/omnibot#24`, 2026-12-16): the run had stopped watching within minutes, but the hourly pass deferred to its 90-minute window.
- **Not webhooks:** a target webhook needs admin there, which fork mode exists to avoid; fork events don't report upstream pushes; a GitHub App needs a new credential type and a public endpoint. A poll costs one request per branch, and a 304 is free against the rate limit.
- **One schedule, two cadences** (`SKIP` overlap), so a poll and a full pass can never both plan a fix for one PR.
- **Settled only once GitHub has looked:** mergeability is computed lazily after a push, and recording on `unknown` would hide the move until the next full visit.
- **The run says when it's done**, behind a `workflow.patched` marker so in-flight runs replay without it.

**Don't:** poll per PR rather than per branch; record a base as settled while
`unknown`, inside the watch, or after a failed write; add a second schedule; drop
the age window.
