# Workflow decisions (`WF`)

Decisions behind the Temporal pipelines, the cartography sync worker, and CVE
dependency remediation. For configuration, see
[built-in workflows](../../install/built-in-workflows.md) and
[cartography sync](../../install/cartography-sync.md).

Primary code: `reporting/temporal_workflows/`, `cartography_sync/`,
`reporting/services/sandbox_remediation.py`,
`reporting/services/sandbox_agent.py`, `reporting/services/github_checks.py`,
`reporting/services/remediation_tracking.py`.

## WF-001 — Workflows are deterministic; all I/O lives in activities

**Applies to:** `reporting/temporal_workflows/`

Workflow code uses dataclasses and pure helpers from `shared.py` only.
Everything that touches the world belongs in `activities.py`, and AI sessions go
through `headless_chat.run_headless_chat`.

**Why:** Temporal replays workflow code. Non-determinism there is not a bug you
find in testing.

`ChatStepFanoutWorkflow` follows the same split at a finer grain: it decides
*which* plan steps run concurrently and does nothing else, while every model
call, tool call, store write and sandbox operation stays in the activity it
schedules ([AGT-018](chat-agent.md#agt-018)).

## WF-002 — Code-defined workflows are top-level activity types

**Applies to:** `WORKFLOW_REGISTRY`, `workflows.normalized_stages`

Each registered workflow is its own activity type, and the activity starts it as
an awaited child workflow. The former `workflow`/`temporal` dispatcher module is
removed; stored activities using the old `type: workflow` sub-type are migrated
on read, and new saves reject it.

**Why:** a dispatcher module meant the activity type said nothing about what
would run, so neither validation nor the UI could reason about it.

## WF-003 — The cartography registry is the security boundary

**Applies to:** `cartography_sync/registry.py`

Per-module typed flag allowlists, fixed credential env-var names and paths,
argv-list exec (**never** a shell), and a scrubbed subprocess env.

**The activity re-validates params, re-enforces `CARTOGRAPHY_ENABLED_MODULES`,
and rebuilds argv worker-side.** That is what makes a forged Temporal payload
unable to escape the allowlist — the caller's argv is never trusted.

`cartography_sync` must **not** import `reporting.*` (that pulls pydantic
settings): it reads plain env vars. `registry`/`shared` stay stdlib-only;
`activities`/`worker` may use temporalio.

The worker runs as a separate image on its own task queue, holding only
cartography intel credentials.

## WF-004 — One module per subprocess, with a fixed workflow ID as the mutex

**Applies to:** `cartography_module` child workflows

Each subprocess runs exactly one `--selected-modules` stage, as a child workflow
whose fixed ID (`seizu-cartography-module:{module}`) is the per-module mutex.

**Why:** concurrent same-module syncs race on cartography's update tags. The
pipeline waits up to `CARTOGRAPHY_MODULE_WAIT_SECONDS`.

`create-indexes` and `analysis` are ordinary selectable modules that users place
explicitly — nothing is injected implicitly.

## WF-005 — Remediation uses two sandboxes so the GitHub token never meets untrusted code

**Applies to:** `reporting/services/sandbox_remediation.py`

*Agent sandbox:* install (no secrets) → clone/branch (GH token via
`gh auth setup-git`, never on disk or in a URL, **pre-agent**) → guard (skip if
an open PR exists) → agent run (**provider key only, never the GH token**) →
extract the change as a base64 git diff.

*Fresh push sandbox* (never ran the agent, npm, or tests): apply the patch to a
clean clone, commit, push, `gh pr create`.

**Why two:** an agent-planted git hook or PATH shadow in the first sandbox
cannot reach the token, because the token is only ever present in a VM that
never executed repository code. Per-command env isolation
(`run_bash_streaming(envs=...)`) enforces the split within each.

Branches are version-keyed (`seizu/dependency-update/{eco}-{pkg}-{version}`,
hash fallback). Which PR a run converges on, and what replaces what, is decided
from the report store, not from the branch name (WF-012); the guard phase stays
as a fallback for PRs opened before tracking existed.

`REMEDIATION_USE_FORK` pushes to a bot-owned fork instead and opens the PR
cross-repo, so the token needs no write access to target repos.

## WF-006 — CI watching and PR comments happen worker-side, never in the sandbox

**Applies to:** `reporting/services/github_checks.py`

Durable timers plus a read-only worker-side client poll the PR's CI every
`REMEDIATION_CI_POLL_SECONDS` up to `REMEDIATION_CI_MAX_WAIT_SECONDS` (0
disables), ignoring checks queued past `REMEDIATION_CI_QUEUED_STUCK_SECONDS` and
cancelled/stale runs.

On settled failures, up to `REMEDIATION_CI_FIX_MAX_ATTEMPTS` fix-mode sessions
run with the same two-sandbox isolation: check out the existing PR branch,
extract only new commits, fast-forward push — **no force, no `gh pr create`**.

Where the failure is unrelated to the upgrade, the agent writes a PR-comment
file. It is posted worker-side through a **fixed sanitized template** —
block-quoted, @-mentions and slash-commands neutralized, length-capped — and
**never verbatim**. The agent never gets credentials.

**Why:** the agent's output is untrusted text. Posting it verbatim under the
bot's identity would let repository content drive GitHub automation.

## WF-007 — Remediation is enabled by configuration, not by a flag or a permission

**Applies to:** `sandbox_remediation`, `SANDBOX_AGENT_*`

Configured (`REMEDIATION_GITHUB_TOKEN` + an agent key) means enabled. There is
no per-user permission and no enable flag, because scheduled queries are
admin-managed and `scheduled_queries:write` is re-checked per run.

**Agent credentials are exposed to untrusted repository code**, so:

- `SANDBOX_AGENT_API_KEY_COMMAND` mints short-lived per-run keys
  (**recommended**; a static key warns).
- `SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED` instead runs a LiteLLM proxy in a
  *third* sandbox holding the real key, handing the agent only the proxy's
  ephemeral master key, which dies at teardown. Per-key `/key/generate` needs a
  DB we don't run, so the config sets an in-memory `max_budget` cap instead.
  That proxy sandbox stays private (`allow_public_traffic=false`), reached via
  E2B's traffic-access token sent as a custom header per
  `SubagentProvider.proxy_transport`.

**Unverified:** the LiteLLM↔CLI wire. `make remediation_smoke SMOKE_PROXY=1`
probes it — smoke-test before production.

With models on Bedrock none of this applies: the agent holds a short-lived
Bedrock credential, minted per run or the runtime role's own, and the proxy is
refused (SBX-022).

Keeping CVE ids out of PRs is prompt-only (they are public). Workflow-supplied
repo/branch values are regex-validated and reach scripts only via env vars. PR
review is the gate.

## WF-008 — The proxy sandbox runs a hash-locked requirement set — partly superseded by WF-011

**Superseded in part by:** WF-011. The requirement set is still hash-locked,
with FastAPI pinned as a ceiling and the import checked, but in the proxy image
of mappedsky/seizu-e2b-sandbox-image, and the proxy runs only from a template of
it. The run-time install, the lock file in this repository, its runtime header
and `make lock_proxy_requirements` / `make build_proxy_template` are gone. The
rest of this entry records why the set is pinned at all.

**Applies to (formerly):** `sandbox_agent.proxy_install_plan`,
`reporting/services/sandbox_proxy_requirements.txt`,
`SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS_FILE` / `_TEMPLATE`

**The requirement set is a hash-locked file, not a requirement string.** There
is no setting naming what to install: `make lock_proxy_requirements` compiles a
fully resolved, hashed lock (whose header records the file, requirements and
runtime it came from, so re-locking needs no arguments and cannot overwrite a
different lock — a configured lock that cannot be read from the maintenance
container is an error, never a silent fallback to the checked-in one), and
`_REQUIREMENTS_FILE` chooses *which* lock. A
requirement string alongside a lock is a second source of truth that can
silently disagree with it — the earlier design did exactly that, and a bumped
pin quietly downgraded the install to top-level-only.

It reaches the sandbox one of two ways, and these are separate concerns:

- **A template** (`SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE`): an image the
  operator supplied. The run uses it **as built** — no install, and no
  inspection of what it contains. Its only contract is that it can run a LiteLLM
  proxy.
- **No template:** the run provisions the base image itself, installing the lock
  with `pip --no-deps --require-hashes` and importing
  `litellm.proxy.proxy_server` before reporting success. It installs
  unconditionally rather than skipping when a LiteLLM is already present.

`build_proxy_template` builds from the same `proxy_install_plan()`, so *our*
template contains what a templateless run would install.

**A lock is valid only if every recorded field is present** — requirements,
python, machine, platform, hashes. Partial acceptance means each consumer
invents the rest, and the failure is destructive rather than loud: re-locking a
lock with no recorded requirements compiles *nothing* over it, and one with no
recorded platform quietly retargets an ARM lock at x86_64. `_parse_proxy_lock`
is the single definition, and it names what is missing.

**A lock is only valid for the runtime it was resolved for** — its hashes cover
wheels for one python ABI and architecture — so the header records them and the
install compares the sandbox against them **before running pip**, failing with
a re-lock instruction. Otherwise a base-image upgrade, or a self-hosted
`SANDBOX_DOMAIN` backend on another architecture, produces a wall of "no
matching distribution" inside a sandbox nobody is watching. Locks for other
runtimes are a supported configuration, not a fork:
`make lock_proxy_requirements PYTHON_VERSION=… PLATFORM=… OUTPUT=…`.

**The target runtime is measured rather than declared** when `SANDBOX_API_KEY`
is available: the generator opens a real templateless sandbox and reads its
python and architecture. Declaring it is how the lock came to target python 3.11
(the `e2bdev/base` image) while sandboxes run 3.13 — a discrepancy nothing could
catch before install time. The recorded *platform* still wins over a measurement
when the architecture is unchanged, because `uname -m` cannot distinguish
gnu from musl.

**Why:** the original `command -v litellm || pip install 'litellm[proxy]'` was
a dependency-resolution time bomb. LiteLLM's proxy extra allows a range of
FastAPI versions, FastAPI removed `get_flat_dependant` — which LiteLLM's
proxy imports — and every remediation run started failing with nothing changed
here. The presence check made it worse: it would happily use an unrelated
LiteLLM baked into an image.

Pinning only the top level does not close that: LiteLLM leaves FastAPI,
pydantic, aiohttp, openai and httpx on ranges, so the same failure mode survives
one level down. This sandbox holds the **real provider key**, so what executes
in it should be a fixed set of artifacts, not a resolution.

**FastAPI is pinned alongside LiteLLM, and the pin is a ceiling.** LiteLLM 1.96.0
asks for `fastapi<1.0,>=0.136.3` and still imports `get_flat_dependant`, which
FastAPI dropped in **0.140.7** — so resolving its range freely picks a FastAPI
whose proxy cannot import, exactly the original failure. `0.140.6` is the newest
that works; a security bump of LiteLLM's transitive tree therefore re-locks as
`REQUIREMENTS="litellm[proxy]==<v> fastapi==<newest still exporting it>"`. Check
whether a newer LiteLLM has dropped that import before raising the FastAPI pin —
and prove the pair with an install + `litellm.proxy.proxy_server` import in a
real templateless sandbox, because nothing else catches it.

Three details are non-obvious, and each was found by a failure rather than by
reading:

- `uv pip compile --no-config`, or this project's own `[tool.uv]`
  constraint-dependencies are applied to the sandbox's resolution — where they
  make it unsolvable against the lock's exact FastAPI pin.
- The resolution targets the **sandbox's** interpreter, on linux x86_64. An E2B
  sandbox with no template runs python **3.13**; the `e2bdev/base` docker image
  is **3.11**; neither is this project's. A lock built for the wrong one
  installs fine locally and fails in the sandbox, because the hashes cover
  wheels for another ABI — which is why `build_proxy_template` builds from
  `python:<the lock's python>` rather than a fixed base image, and why the
  target is recorded in the lock and re-checked in the sandbox.
  `make lock_proxy_requirements` runs in `seizu-temporal-worker`, the service
  that holds the proxy configuration.
- `pip install --no-deps`. The lock is the complete closure, so pip has nothing
  to resolve — and the base image's pip (23.2.1) otherwise rejects the whole
  install because `mcp` names `pyjwt[crypto]>=…`, which that version treats as
  unpinned even though the lock pins `pyjwt`.

The import check exists because the failure mode without it is bad: the CLI dies
in a backgrounded `nohup`, the phase reports a health-check timeout two minutes
later, and the real `ImportError` is only in a log tail. Bumping the pin is a
deliberate act — verify with `make remediation_smoke SMOKE_PROXY=1`.

The same validation is what makes the operator-supplied list safe to word-split
unquoted in the fallback install command; it is re-checked in `credential_proxy`
so direct callers cannot skip it.

The install phase was briefly kept for templated runs too (pip short-circuits on
satisfied pins, so a drifted template would self-correct). That was dropped
deliberately: it conflated two ownership models. Building an image *is* the
operator saying "this is the environment"; re-installing over it at run time
makes the template advisory and hides which set actually ran.

**A template is deliberately not verified against the lock**, either — no marker
file, no digest comparison. The checked-in lock is one valid answer, not the
definition of a correct proxy: it drifts from upstream by design, and an
operator may legitimately want a newer LiteLLM, or an image built from something
else entirely. Requiring a match would make `build_proxy_template` the only
supported way to have a template, which is not the intent. The accepted cost:
nothing notices a stale template, and a template with no LiteLLM at all fails at
`proxy_start` (health check plus the LiteLLM log) rather than at install.

## WF-009 — Remediation failures name the step they happened in

**Applies to:** `sandbox_remediation._run`, `sandbox_agent.PhaseReporter`

A failed run reports `"<step> phase: <detail>"`, falling back to the exception
type when the provider's exception carries no message.

**Why:** the sandbox provider raises a bare "command exited with code 1 and
error:" — often with an empty message, since the detail went to stdout. The
step is the first thing an operator needs and the one thing that message never
contains.

**Commands are not the only steps.** Sandbox creation (where a template that
does not exist fails), config writes, host/token resolution, the patch handoff
and teardown all sit *between* commands, and attributing those to whichever
command ran last is worse than saying nothing. So `_sandbox()` names a
sandbox for its whole lifetime — including `<name>_teardown`, set only once the
body has completed — and `credential_proxy` reports its own internal steps
through the `report_phase` callback rather than the caller guessing.

**Command timeouts carry their own bound.** `PhaseTimeout` records the phase and
the seconds that actually elapsed, because the proxy phases run under fixed
bounds (600s/240s) far below `REMEDIATION_TIMEOUT_SECONDS` — reporting the
run-wide deadline for one of them names a duration that never passed.

## WF-010 — Headless profile choices resolve in activities before workflow dispatch

**Applies to:** `load_scheduled_chat`, `build_code_workflow_input`,
`ScheduledChatDefinition.resolved_model_profile`,
`AgentChatInput.resolved_model_profile`

The activities that load a scheduled chat or build an `agent_chat` input resolve
its selected/default model profile and place the complete snapshot in the child
workflow input. Workflow code only carries that dataclass value; the activity
that runs the agent validates it and passes it to the shared headless runner.

**Why:** database access in workflow code is non-deterministic (WF-001), while
resolving only in the eventual run activity allows catalog edits between
dispatch and execution to change the run. The loading/build activity is the
last deterministic-history boundary at which mutable configuration can be
captured once.

## WF-011 — The agent's and the proxy's E2B templates are built outside Seizu, and required

**Applies to:** `sandbox_agent.agent_template`, `sandbox_agent.proxy_template`,
`sandbox_agent.agent_config_error`, `sandbox_remediation.run_remediation`,
`SANDBOX_AGENT_E2B_TEMPLATE`, `SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE`,
mappedsky/seizu-e2b-sandbox-image

On E2B cloud a remediation run's sandboxes come from two templates built from
images of
[mappedsky/seizu-e2b-sandbox-image](https://github.com/mappedsky/seizu-e2b-sandbox-image),
the counterpart of the Bedrock images (SBX-021, SBX-022): the agent template
(git, gh, Node.js, uv and the three CLIs) for both the agent and the push
sandbox, and the proxy template (LiteLLM's proxy, hash-locked, and curl). A run
is refused without the one it needs. Seizu installs nothing into either at run
time. The repository publishes attested images to GHCR; its builder turns one,
named by digest, into a template in the operator's E2B team and checks it in a
sandbox. Operators pin the result as `<name>:<build id>`.

**Why:**

- **The defaults ran unpinned images.** With `SANDBOX_AGENT_TEMPLATE` empty,
  the agent ran on E2B's first-party `claude`/`codex`/`opencode` templates,
  which E2B can rebuild at any time, and every E2B push sandbox downloaded `gh`
  from GitHub releases at run time. Bedrock already required one pinned image;
  E2B now matches it, so both providers' supply chain is a set of pinned files
  Dependabot watches, in repositories whose CI builds and checks them.
- **The proxy's run-time install was the risky path, not a fallback.** It
  installed LiteLLM from PyPI, on every run, into the sandbox holding the real
  provider key (~33 s from create to serving, against ~12 s from a template,
  measured on E2B cloud), and WF-008's lock header, runtime probe and mismatch
  check existed only to make that install safe. In an image the set is resolved
  once, for the image's own interpreter, and the image's CI starts the proxy
  from Seizu's config shape before anything is published.
- **An image, not a template defined in E2B's SDK.** A Dockerfile lets CI build
  and check both images with no E2B key, so pull requests from forks are
  checked too. Publishing attests the digest, and E2B builds only from an
  attested digest: the publish workflow verifies the attestation first, and the
  builder refuses an image named by tag.
- **Build ids, not tags.** E2B tags can be reassigned by anyone holding the
  team's API key, and Seizu holds one. A build id cannot be.
- **The push sandbox moves onto the agent template.** Its isolation is that it
  is fresh and never ran the agent (WF-005), not that its image lacks the CLIs.
  Bedrock's push sandbox was already a session of the agent's runtime.
- **Removed settings refuse a run** rather than being ignored. An empty
  `SANDBOX_AGENT_TEMPLATE` meant "E2B's template", and a set
  `SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS_FILE` meant "install this", so a
  silently ignored leftover would run something other than what it says.

**Cost:** a self-hosted E2B backend (`SANDBOX_DOMAIN`) ignores templates. The
agent still runs there, because the install step (`command -v` guarded, `gh`
pinned by version and checksum) is kept for it, but the credential proxy does
not: nothing installs LiteLLM at run time any more.

**Don't:** reinstall LiteLLM at run time, or install over a template "to make
sure"; default the agent template to E2B's first-party ones; build a template
from a tag.

## WF-012 — Remediation records its forks and PRs, and keeps one open PR per dependency

**Applies to:** `reporting/services/remediation_tracking.py`,
`run_dependency_remediation`, `reconcile_remediation_pull_request`,
`RemediationReconcileWorkflow`, `remediation_forks`,
`remediation_pull_requests`, `remediation_events` (migration `0019`)

Remediation records every fork it pushes to and every PR it opens (or finds
already open) in the report store, and decides from those rows -- refreshed
from GitHub first -- what a run does for a (repository, ecosystem, package):

| Tracked PR for the package | Run |
|----------------------------|-----|
| Open, same target version | Skip; converge on it |
| Open, newer or equal version | Skip; converge on it |
| Merged, same or newer version | Skip |
| Closed by someone other than Seizu, same version | Skip: a maintainer's "no" stands |
| Closed by someone other than Seizu, other version | Run |
| Open, older version | Run, then close the old PR with a comment linking the new one |
| Closed by Seizu (`superseded`, `unneeded`) | Not a "no"; ignored |

A Temporal Schedule (`seizu-remediation-reconcile`) revisits open rows after
the run that opened them has ended: it records merges, closes and CI state;
closes a PR as `unneeded` when the open-vulnerability query of the activity
that recorded it returns zero open vulnerabilities for its package; and resumes the CI-fix loop (WF-006)
on a failing head no fix was spent on, within the per-PR
`REMEDIATION_CI_FIX_MAX_ATTEMPTS` budget, which the in-run watch and every pass
share through the row.

**Why:**

- **Forking is not idempotent.** `POST /repos/{repo}/forks` with an
  `organization` creates a new fork beside an existing one. A fork-mode smoke
  test against `mappedsky/omnibot` on 2026-12-11 made `omnibot-4` although
  `omnibot` existed, and the fork org held five copies of one repository. The
  recorded fork is reused, an unrecorded `{owner}/{name}` that is already a
  fork of the target is adopted (which also absorbs the forks made before
  tracking), and only then is one created, recording the name GitHub gave it.
- **A branch name cannot say what superseded what.** Keyed on the target
  version, a higher fixed version got a new branch and a new PR, and the old
  one stayed open forever, redundant and conflicting.
- **Replace, don't rewrite.** A newer version opens a new PR and closes the
  old one with a link, rather than force-pushing the old branch: the branch
  name carries the version, a reviewed branch is never rewritten under its
  reviewers, and the closed PR keeps its history.
- **"Fixed" is asked of the graph, not inferred from a run.** A run's rows are
  what its query selected -- the seed query selects alerts created in the last
  24 hours, and a run with no rows never starts -- so a package missing from a
  run says nothing about whether it is still vulnerable. The open-alert query
  is authoritative; no row or an error means "unknown", and nothing closes.
- **Seizu's own closures are recorded before the PR closes.** The row moves to
  `superseded`/`unneeded` first, so a later refresh never reads Seizu's close
  as a maintainer declining the version; a failed close puts the row back.
- **Only remediation's own PRs are recorded, and only recorded PRs are
  written to.** The guard finds an open PR by head-branch name, and a name is
  not ownership: anyone can open a PR from a branch called
  `seizu/dependency-update/...`, and adopting it would let reconciliation
  rebase, force-push or close someone else's work. A PR is recorded only when
  the token's account opened it from a branch on the target or on a fork that
  account, `REMEDIATION_FORK_ORG` or a recorded fork row owns; the conflict fix
  checks again before its force-push. The guard applies the same rule before
  it skips a run: the name is predictable, so skipping on any match let anyone
  stop remediation of a package by opening a PR from that branch name.
- **A run that cannot tell whether a PR exists stops, and creating a PR never
  rewrites a branch a PR uses.** The guard once read a failed lookup as "no
  PR", and the create push was `--force`, so one GitHub error could rewrite a
  branch under review. The guard's failure now fails the run, and the push
  creates the branch with an empty lease; an existing branch is replaced only
  when no PR (open or closed) from that head owner uses it -- the leftover of a
  run that pushed but opened no PR -- and only at the commit it observed.
- **Every reconciliation write re-checks the creator.** A pass acts long after
  the run, so a creator archived or stripped of `workflows:write` since then
  must stop the automation, as it stops their CI and conflict fixes. Checking
  only in the fix activities left closes and GitHub rebases running for a user
  who no longer had the authority.
- **No lookup is truncated.** `decide` reads every open, merged and closed row
  for the package: with a row limit, an older open or merged PR past it is
  invisible and the run opens a duplicate. A pass visits a bounded number of
  open rows (workflow history stays small) but takes the least recently
  visited first, so every row is reached; ordering by creation left the
  oldest rows past the bound unvisited forever. A visit is stamped before
  GitHub is read: stamped only on success, rows whose reads kept failing held
  the front of the queue and could fill every pass.
- **The open-vulnerability query is workflow config, stored on the PR.**
  Where vulnerabilities live in the graph is a property of the workflow that
  found them -- the same graph can hold cartography's `SecurityIssue` nodes,
  another scanner's, or both -- not of the deployment, so one global setting
  would answer for every workflow at once. The pass outlives the run, so each
  row keeps the query of the run that last recorded it, beside that run's
  creator, whose authority the query then runs under. It is user-supplied
  Cypher, so it is held to the query activity's read-only validation on save
  and again before it runs.
- **The run that opened a PR owns its CI until its watch ends.**
  Reconciliation starts no fix on a PR until that run records the end of its
  watch (WF-014), or, if it never does, until the PR is older than
  `REMEDIATION_CI_MAX_WAIT_SECONDS + REMEDIATION_TIMEOUT_SECONDS`, so the two
  never fix one failure twice; a fix is counted when its agent starts, against
  the head it was for (WF-013).

Seizu closes PRs; it never deletes forks or branches -- that would need
`delete_repo` on the bot token, a wider scope than remediation otherwise needs.
Every GitHub call stays worker-side with `REMEDIATION_GITHUB_TOKEN` (WF-005),
retries converge on one row keyed on (host, repository, PR number), and CVE
ids are stored only in these rows, never in a title, body, branch or comment.

**Not done:** grouping several packages into one PR; a cool-off before a newer
version may follow a maintainer's close. Rebasing a PR whose base moved is
WF-013.

**Don't:** treat `POST /forks` as find-or-create; decide supersession or skips
from branch names; adopt a PR, or skip a run, on its branch name alone;
read a failed PR lookup as "none"; force-push a branch on the create path; write to a PR without
re-checking its creator; put a row limit on `decide`'s lookup; close a PR
because its package is absent from one run's rows; post agent text in a
lifecycle comment.

## WF-013 — A remediation PR is rebased only when merging needs it

**Applies to:** `reconcile_remediation_pull_request`,
`run_dependency_conflict_fix`, `sandbox_remediation.run_conflict_fix`,
`github_checks.rebase_pull`, `remediation_pull_requests.rebased_onto_sha` /
`conflict_fix_attempts`

The reconciliation pass (WF-012) acts on a moved base branch only through
GitHub's `mergeable_state`:

| `mergeable_state` | Action |
|-------------------|--------|
| `dirty` (conflicts) | Conflict fix: the PR's change is rebuilt on the latest base, the coding agent resolves what does not apply, and the PR branch is replaced with one commit. Within `REMEDIATION_CONFLICT_FIX_MAX_ATTEMPTS`. |
| `behind` (the base requires up-to-date branches) | GitHub rebases the branch (GraphQL `updatePullRequestBranch`, `updateMethod: REBASE`), when `REMEDIATION_REBASE_WHEN_BEHIND`. A refusal becomes a conflict fix. |
| anything else | Nothing |

In one pass: a conflict first, else a CI fix (WF-006), else a `behind`
rebase. A GitHub rebase, a conflict fix whose agent started, and one that
re-applied cleanly without the agent each record the base commit they were made
onto, and none is tried again until the base has moved past it. A conflict or
CI fix counts against its budget only once its agent starts; one that fails
before then records nothing and is tried again at the PR's next visit. Nothing
here runs inside the window the opening run may still be watching (WF-012).

**Why:**

- **A moved base alone is not a reason.** Each rebase re-runs CI and rewrites a
  branch under its reviewers. GitHub reports `behind` only when the base
  branch's protection requires up-to-date branches, which is exactly "cannot
  merge until rebased"; an out-of-date branch that is otherwise `clean` merges
  as it is.
- **A clean rebase needs no sandbox.** GitHub replays the commits server-side,
  and `expectedHeadOid` makes it refuse rather than overwrite a branch someone
  pushed to. Nothing is cloned and no agent runs. The REST `update-branch`
  endpoint only merges, hence GraphQL.
- **A conflict is rebuilt, not replayed.** `git merge --squash` re-applies the
  PR's whole change to a branch made from the base, so the agent resolves each
  conflict once rather than once per commit (CI-fix commits included), and when
  nothing conflicts (a rebase GitHub refused can still re-apply cleanly as one
  change) the agent never runs. The result is one commit, the shape a freshly
  opened PR has.
- **The push is leased.** `--force-with-lease` names the head the conflict was
  observed on, the setup phase checks the same head before anything runs, and
  the activity checks it before any sandbox: a commit pushed in the meantime
  stops the fix instead of being overwritten.
- **Isolation is WF-005's.** The token-holding setup phase only clones, fetches
  and runs `git merge --squash` (nothing from the repository configures git),
  the agent runs with no token, and a fresh push sandbox rebuilds the commit
  on the base commit setup reported, so the patch applies to exactly the tree
  the agent saw.
- **Conflicts come before CI fixes; CI fixes before `behind` rebases.** A
  conflicting PR often has no CI run (pull-request workflows need a merge
  commit), and a fix pushed onto it is wasted. On a busy base branch a PR is
  `behind` again by every pass, so rebasing first would starve the CI fix
  forever; once the fix budget is spent, the rebase goes ahead.
- **Once per base commit bounds a hopeless conflict** to one agent session per
  movement of the base, and the budget bounds it overall.
- **The budget counts agent sessions, not runs.** It bounds what the agent
  spends, so it is taken as the agent starts (`on_agent_start`, before the
  session, so a worker that dies mid-session still counted it). Counting when a
  fix was planned let a failure before the agent spend both an attempt and the
  base commit: the first live conflict fix (below) failed in setup and left the
  PR unfixable until its base moved again. A failure before the agent costs a
  clone and no model calls, and with the base unrecorded it recurs at most once
  per full visit.

Measured against real repositories with the phase scripts (a local harness,
2026-12-11): a PR branch more than 50 commits behind needs the setup phase's
deepening before the two branches share a merge base, and a fork whose base
branch was not synced rejects a push from a shallow clone ("shallow update not
allowed") — hence the full-history retry in the push phase, which keeps the
lease.

The first conflict fix against a live PR (`mappedsky/omnibot#24`, 2026-12-16)
failed in setup with exit 1, although the script had listed the conflicting
files and run `exit 0`. E2B runs each command in a bash login shell, whose
`exit` builtin also runs `~/.bash_logout`; the agent image's calls
`clear_console`, which fails without a terminal, and its status replaced the
script's. A test harness running the script under plain `bash` cannot see this.
Every phase script therefore runs in a subshell
(`sandbox_remediation.in_subshell`), whose `exit` never reaches the login shell.

The retry then resolved the conflicts and force-pushed the branch, and failed
reading the PR's URL back: `gh pr view <branch>` finds only a PR whose head is
on the target repository, so in fork mode it finds none. Every lookup of an
existing PR passes `OWNER:BRANCH` when the head is a fork (`_PR_LOOKUP`, and the
create path's fallback); `gh pr list --head` matches a branch name in any
repository and filters on the owner itself.

**Don't:** rebase because the base moved when the PR can merge; replay commits
one by one to resolve a conflict; push a rebuilt branch without the lease; let
anything run in a token-holding sandbox after the agent has; run a phase script
outside `in_subshell`; count a fix attempt anywhere but as its agent starts;
look an existing PR up by a bare branch name.

## WF-014 — Moved base branches are found by polling, and a run hands its PR over when its watch ends

**Applies to:** `plan_remediation_reconcile_pass`, `end_remediation_run_watch`,
`reconcile_remediation_pull_request`, `github_checks.branch_head_sha`,
`remediation_tracking.base_polling`, `remediation_pull_requests.base_sha_seen` /
`run_watch_ended_at`, `REMEDIATION_BASE_POLL_INTERVAL_SECONDS`

The reconciliation schedule (WF-012) fires every
`REMEDIATION_BASE_POLL_INTERVAL_SECONDS` (default 300). Each pass reads the
head of every base branch an open tracked PR targets, one conditional request
per distinct branch, and visits a PR when its base head differs from
`base_sha_seen` and its opening run is no longer watching it, or when its full
visit is due (`REMEDIATION_RECONCILE_INTERVAL_SECONDS` since it was last
reconciled, within one poll). A visit records the polled commit as
`base_sha_seen` only once GitHub has compared the branch with it
(`mergeable_state` not `unknown`), the run's watch is over, and nothing failed.
The run that opened a PR records `run_watch_ended_at` when it stops watching
it; reconciliation acts on the PR from then on, and the age window of WF-012
remains for a run that ended without saying so.

**Why:**

- **A conflict waited up to two hours.** On 2026-12-16 a base push made
  `mappedsky/omnibot#24` conflict at 08:17, four minutes after its run opened
  it. The hourly pass at 09:00 skipped it as still inside the run's 90-minute
  window, though the run had stopped watching at 08:17 (the repository has no
  CI), and the fix could start no sooner than the 10:00 pass.
- **Not webhooks.** Dependabot hears a base push at once because it runs inside
  GitHub. A repository or organization webhook on the targets needs admin there,
  which the fork mode exists to avoid (the token needs no write access to a
  target), and events on the bot's fork say nothing about pushes to the
  upstream base. A GitHub App installed on the target organizations would
  receive them, at the price of a new credential type and a public endpoint;
  polling needs neither. A poll costs one request per base branch, not per PR,
  and a 304 to a conditional request does not count against the token's rate
  limit, so an unchanged branch is free.
- **One schedule, two cadences.** A second schedule for polling would run
  beside the full pass, and both could plan a conflict fix for one PR at once.
  One schedule whose overlap policy is `SKIP` keeps passes serial, and the
  full visit keeps its own cadence through `reconciled_at`.
- **A base is settled only once GitHub has looked at it.** GitHub computes
  mergeability lazily after a base push, and the first read can say `unknown`.
  Recording the commit then would hide the move until the next full visit; not
  recording it makes the next poll ask again. The same holds inside the run's
  watch, where the pass decides nothing, and after a failed GitHub write, which
  the next poll retries.
- **The run says when it is done.** The age window assumes the longest watch a
  run could have; most end far sooner (no CI, checks that pass, a spent fix
  budget). Recording the end lets reconciliation act on the next poll rather
  than an hour and a half later. The call is behind a `workflow.patched` marker,
  so a run already in flight replays without it, and its PR falls back to the
  window.

**Don't:** poll per PR rather than per base branch; record a base as settled
while `mergeable_state` is `unknown`, inside the run's watch, or after a failed
write; add a second schedule for polling; drop the age window, which is what
covers a run that died before recording the end of its watch.
