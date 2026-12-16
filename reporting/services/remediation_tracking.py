"""The lifecycle of what CVE remediation creates on GitHub, recorded in the report store.

The ``cve_dependency_remediation`` workflow and the remediation reconciliation
schedule own the forks and pull requests they open through this module. GitHub
is what the records are reconciled against; the records are Seizu's memory of
which fork, which PR and which version, so no run has to rediscover them from
branch-name conventions. **Decisions: WF-012.**

- **Forks** (:func:`ensure_fork`): one per (target repository, host, fork
  owner). A recorded fork is reused; an unrecorded one is adopted when the
  conventionally named repository is already a fork of the target; only then is
  a fork created, and the name GitHub actually gave it is recorded.
- **Pull requests** (:func:`decide`, :func:`record_pull_request`,
  :func:`supersede`): one open PR per (repository, ecosystem, package). A run
  converges on an open PR for the same or a newer version, respects a merge and
  a maintainer's close of that version, and replaces an open PR for an older
  version by opening the new one and closing the old one with a link.
- **Follow-up** (:func:`observe_ci`, :func:`vulnerability_still_open`,
  :func:`close_unneeded`): CI, merge and close state observed by the in-run
  watch and the reconciliation schedule, and closure of a PR the graph shows is
  no longer needed.

Seizu closes pull requests; it never deletes forks or branches.

Every GitHub call here runs worker-side with ``REMEDIATION_GITHUB_TOKEN``,
never in a sandbox (WF-005, WF-006). Comments Seizu posts are fixed,
server-owned text that never names a CVE.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from reporting import settings
from reporting.schema.remediation import (
    TERMINAL_STATES,
    RemediationFork,
    RemediationPullRequest,
    RemediationPullRequestState,
)
from reporting.services import github_checks, report_store
from reporting.temporal_workflows.shared import PrCiStatusResult

logger = logging.getLogger(__name__)

# "Bump requests from 2.31.0 to 2.32.4" -- the title the agent is asked to write.
_TITLE_VERSIONS_RE = re.compile(r"\bfrom\s+v?(\S+?)\s+to\s+v?(\S+?)\s*$", re.IGNORECASE)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def github_host() -> str:
    return settings.REMEDIATION_GITHUB_HOST


def base_polling() -> bool:
    """Whether reconciliation passes run between full visits to catch moved base branches."""
    return 0 < settings.REMEDIATION_BASE_POLL_INTERVAL_SECONDS < settings.REMEDIATION_RECONCILE_INTERVAL_SECONDS


def pass_interval_seconds() -> int:
    """Seconds between reconciliation passes."""
    if base_polling():
        return settings.REMEDIATION_BASE_POLL_INTERVAL_SECONDS
    return settings.REMEDIATION_RECONCILE_INTERVAL_SECONDS


# --- Versions ---------------------------------------------------------------


def _numeric_key(version: str) -> tuple[int, ...]:
    """Dependency-free numeric ordering key (2.10.0 > 2.9.0); ignores suffixes."""
    return tuple(int(p) for p in re.findall(r"\d+", version)) or (0,)


def compare_versions(left: str, right: str) -> int:
    """Order two versions: negative, zero or positive, like ``cmp``.

    Uses ``packaging.version`` (PEP 440, pre-releases included) when both parse
    and falls back to a numeric key for ecosystems it does not understand.
    """
    try:
        from packaging.version import Version

        a, b = Version(left), Version(right)
        return (a > b) - (a < b)
    except Exception:
        ka, kb = _numeric_key(left), _numeric_key(right)
        if ka == kb:
            return (left > right) - (left < right)
        return (ka > kb) - (ka < kb)


def highest_version(versions: list[str]) -> str | None:
    """The highest of ``versions``, or None when there are none."""
    candidates = sorted({v.strip() for v in versions if v and v.strip()})
    if not candidates:
        return None
    best = candidates[0]
    for candidate in candidates[1:]:
        if compare_versions(candidate, best) > 0:
            best = candidate
    return best


def _same_ecosystem(recorded: str, wanted: str) -> bool:
    return not recorded or not wanted or recorded.lower() == wanted.lower()


# --- Forks ------------------------------------------------------------------


async def ensure_fork(repo: str, *, org: str = "") -> str:
    """Return the full name of the one fork of ``repo`` remediation pushes to.

    Reuses the recorded fork while GitHub still has it as a fork of ``repo``;
    otherwise adopts ``{owner}/{name}`` when that is already such a fork, and
    only then creates one. Whatever name GitHub reports is recorded, so a fork
    GitHub suffixed (``app-1``) or that was renamed is found again next run.
    """
    host = github_host()
    owner = org or await github_checks.token_login()
    now = _now()

    recorded = await report_store.get_remediation_fork(host, repo, owner)
    if recorded is not None:
        current = await github_checks.get_repository(recorded.fork_full_name)
        if current is not None and github_checks.is_fork_of(current, repo):
            full_name = str(current.get("full_name") or recorded.fork_full_name)
            await report_store.put_remediation_fork(
                recorded.model_copy(
                    update={"fork_full_name": full_name, "fork_github_id": current.get("id"), "verified_at": now}
                )
            )
            await github_checks.wait_for_fork_ready(full_name)
            return full_name
        logger.warning(
            "Recorded remediation fork is gone; finding or creating another",
            extra={"repo": repo, "fork": recorded.fork_full_name},
        )
        await report_store.delete_remediation_fork(host, repo, owner)

    conventional = f"{owner}/{repo.split('/', 1)[-1]}"
    candidate = await github_checks.get_repository(conventional)
    if candidate is not None and github_checks.is_fork_of(candidate, repo):
        fork = candidate
        logger.info("Adopted an existing remediation fork", extra={"repo": repo, "fork": fork.get("full_name")})
    else:
        fork = await github_checks.create_fork(repo, org=org)
        logger.info("Created a remediation fork", extra={"repo": repo, "fork": fork.get("full_name")})
    full_name = str(fork["full_name"])
    await report_store.put_remediation_fork(
        RemediationFork(
            github_host=host,
            repo=repo,
            fork_owner=owner,
            fork_full_name=full_name,
            fork_github_id=fork.get("id"),
            created_at=now,
            verified_at=now,
        )
    )
    await github_checks.wait_for_fork_ready(full_name)
    return full_name


# --- Pull request state -------------------------------------------------------


def _state_from_pull(pull: dict[str, Any]) -> RemediationPullRequestState:
    if pull.get("merged") or pull.get("merged_at"):
        return "merged"
    return "open" if pull.get("state") == "open" else "closed"


async def _transition(row: RemediationPullRequest, observed: str, **changes: Any) -> RemediationPullRequest:
    """Apply an observed GitHub state to a row, recording an event when it moves.

    A row Seizu already closed (superseded, unneeded) keeps its state: GitHub
    reporting it closed is the closure Seizu made.
    """
    update: dict[str, Any] = dict(changes)
    moved = row.state == "open" and observed != "open"
    if moved:
        update["state"] = observed
        update["closed_at"] = _now()
    updated = await report_store.update_remediation_pull_request(row.remediation_id, update) if update else row
    if moved:
        await report_store.append_remediation_event(row.remediation_id, observed, {"pr_url": row.pr_url})
        logger.info(
            "Remediation pull request %s",
            observed,
            extra={"repo": row.repo, "pr_url": row.pr_url, "package": row.package},
        )
    return updated or row


async def refresh_state(row: RemediationPullRequest) -> RemediationPullRequest:
    """Bring an open row's merge/close state and head up to date from GitHub.

    Best effort: when GitHub cannot be read the recorded row is returned as is.
    """
    if row.state != "open":
        return row
    try:
        pull = await github_checks.fetch_pull(row.repo, row.pr_number)
    except Exception:
        logger.warning("could not refresh %s", row.pr_url, exc_info=True)
        return row
    head = pull.get("head") or {}
    return await _transition(
        row,
        _state_from_pull(pull),
        head_sha=str(head.get("sha") or row.head_sha),
        mergeable_state=str(pull.get("mergeable_state") or row.mergeable_state),
    )


# --- Deciding what a run does ---------------------------------------------------


@dataclass
class GroupDecision:
    """What a remediation run should do for one (repository, package) group.

    ``run`` False means converge on ``existing`` instead of running the agent;
    ``reason`` says why (``open_pr``, ``newer_open_pr``, ``merged``,
    ``declined``). When ``run`` is True, ``supersedes`` lists the open PRs the
    new one replaces once it exists.
    """

    run: bool
    reason: str = ""
    existing: RemediationPullRequest | None = None
    supersedes: list[RemediationPullRequest] = field(default_factory=list)


async def decide(
    *, repo: str, ecosystem: str, package: str, target_version: str | None, branch_name: str
) -> GroupDecision:
    """Decide whether a group needs a new PR, from the tracked PRs for its package (WF-012).

    - An open, merged, or maintainer-closed PR for the **same** target stops
      the run: converge on it, or respect the merge or the "no".
    - An open PR for a **newer or equal** version stops it too, and so does a
      merged one: the package is already moving past this target.
    - Otherwise the run goes ahead, and replaces every open PR for the package.

    Without a target version, "same" means the same branch, and an open PR
    that does carry a version is kept rather than replaced by one that does not.
    """
    # Every row that can stop or shape the run, however many: a limit here
    # would let an older open or merged PR fall out and be opened again.
    rows = await report_store.list_remediation_pull_requests(
        github_host=github_host(), repo=repo, package=package, states=["open", "merged", "closed"], limit=None
    )
    rows = [await refresh_state(row) for row in rows if _same_ecosystem(row.ecosystem, ecosystem)]

    def same_target(row: RemediationPullRequest) -> bool:
        if target_version and row.to_version:
            return compare_versions(row.to_version, target_version) == 0
        return row.head_branch == branch_name

    for row in rows:  # newest first
        if not same_target(row):
            continue
        if row.state == "open":
            return GroupDecision(run=False, reason="open_pr", existing=row)
        if row.state == "merged":
            return GroupDecision(run=False, reason="merged", existing=row)
        if row.state == "closed":
            return GroupDecision(run=False, reason="declined", existing=row)

    open_rows = [row for row in rows if row.state == "open"]
    for row in open_rows:
        if row.to_version and (target_version is None or compare_versions(row.to_version, target_version) >= 0):
            return GroupDecision(run=False, reason="newer_open_pr", existing=row)
    if target_version:
        for row in rows:
            if row.state == "merged" and row.to_version and compare_versions(row.to_version, target_version) >= 0:
                return GroupDecision(run=False, reason="merged", existing=row)
    return GroupDecision(run=True, supersedes=open_rows)


# --- Recording ------------------------------------------------------------------


class NotRemediationPullRequest(Exception):
    """A pull request remediation did not open, so it may not track or write to it."""


async def ownership_problem(repo: str, pull: dict[str, Any]) -> str | None:
    """Why ``pull`` is not remediation's own PR, or None when it is.

    Remediation's own PR was opened by the ``REMEDIATION_GITHUB_TOKEN`` account,
    from a branch on ``repo`` itself or on a fork that account or
    ``REMEDIATION_FORK_ORG`` owns, or one recorded as remediation's fork of
    ``repo``. Anything else -- a branch that merely shares the name -- is
    someone else's, and nothing may rebase, push to or close it.
    """
    bot = (await github_checks.token_login()).lower()
    author = str((pull.get("user") or {}).get("login") or "")
    if author.lower() != bot:
        return f"it was opened by {author or 'an unknown account'}, not by the remediation account"
    head_repo = str(((pull.get("head") or {}).get("repo") or {}).get("full_name") or "")
    if not head_repo:
        return "its head repository no longer exists"
    if head_repo.lower() == repo.lower():
        return None
    owner = head_repo.split("/", 1)[0]
    if owner.lower() in {bot, settings.REMEDIATION_FORK_ORG.lower()}:
        return None
    fork = await report_store.get_remediation_fork(github_host(), repo, owner)
    if fork is not None and fork.fork_full_name.lower() == head_repo.lower():
        return None
    return f"its branch is on {head_repo}, which is not a remediation fork"


@dataclass
class RunIdentity:
    """Who opened a PR: the workflow, its run and activity, and the creator acting."""

    creator_user_id: str = ""
    scheduled_query_id: str = ""
    workflow_id: str = ""
    workflow_run_id: str = ""
    activity_id: str = ""


async def first_owned_pull_request(repo: str, pr_urls: list[str]) -> str | None:
    """The first of ``pr_urls`` (open PRs on ``repo``) remediation opened, or None.

    The others are logged and ignored: a PR someone else opened from a branch
    of the same name neither blocks a run nor is adopted.
    """
    for url in dict.fromkeys(pr_urls):
        number = github_checks.parse_pr_number(url)
        if number is None:
            continue
        pull = await github_checks.fetch_pull(repo, number)
        if (problem := await ownership_problem(repo, pull)) is None:
            return url
        logger.warning(
            "Ignoring an open pull request remediation did not open",
            extra={"repo": repo, "pr_url": url, "reason": problem},
        )
    return None


async def record_pull_request(
    *,
    repo: str,
    pr_url: str,
    ecosystem: str,
    package: str,
    to_version: str | None,
    cve_ids: list[str],
    identity: RunIdentity,
    event: str,
    open_vulnerabilities_cypher: str = "",
) -> RemediationPullRequest:
    """Record (or update) the row for a PR a run opened or converged on.

    The PR's head, base and title come from the GitHub API, not from what the
    run intended, so the row describes the PR GitHub is actually testing.
    Keyed on (host, repo, number): a retried activity updates the same row.
    Raises :class:`NotRemediationPullRequest`, recording nothing, for a PR
    :func:`ownership_problem` says is someone else's.
    """
    pr_number = github_checks.parse_pr_number(pr_url)
    if pr_number is None:
        raise ValueError(f"cannot parse a PR number from {pr_url!r}")
    pull = await github_checks.fetch_pull(repo, pr_number)
    if (problem := await ownership_problem(repo, pull)) is not None:
        raise NotRemediationPullRequest(f"{pr_url} is not a remediation pull request: {problem}")
    head = pull.get("head") or {}
    base = pull.get("base") or {}
    title_versions = _TITLE_VERSIONS_RE.search(str(pull.get("title") or ""))
    from_version = title_versions.group(1) if title_versions else None
    if to_version is None and title_versions:
        to_version = title_versions.group(2)
    now = _now()
    row = await report_store.record_remediation_pull_request(
        RemediationPullRequest(
            remediation_id=report_store.get_store().generate_id(),
            github_host=github_host(),
            repo=repo,
            pr_number=pr_number,
            pr_url=str(pull.get("html_url") or pr_url),
            pr_node_id=str(pull.get("node_id") or ""),
            base_branch=str(base.get("ref") or ""),
            head_repo=str((head.get("repo") or {}).get("full_name") or ""),
            head_branch=str(head.get("ref") or ""),
            ecosystem=ecosystem,
            package=package,
            from_version=from_version,
            to_version=to_version,
            cve_ids=sorted(set(cve_ids)),
            state=_state_from_pull(pull),
            head_sha=str(head.get("sha") or ""),
            mergeable_state=str(pull.get("mergeable_state") or ""),
            creator_user_id=identity.creator_user_id,
            scheduled_query_id=identity.scheduled_query_id,
            workflow_id=identity.workflow_id,
            workflow_run_id=identity.workflow_run_id,
            activity_id=identity.activity_id,
            open_vulnerabilities_cypher=open_vulnerabilities_cypher,
            created_at=now,
            updated_at=now,
        )
    )
    await report_store.append_remediation_event(
        row.remediation_id,
        event,
        {"workflow_id": identity.workflow_id, "workflow_run_id": identity.workflow_run_id, "pr_url": row.pr_url},
    )
    return row


def _superseded_comment(package: str, replacement: RemediationPullRequest) -> str:
    target = f" to {replacement.to_version}" if replacement.to_version else ""
    return (
        f"Superseded by {replacement.pr_url}, which updates `{package}`{target}.\n\n"
        "_Closed by the Seizu dependency-update workflow._"
    )


_UNNEEDED_COMMENT = (
    "Closing: this dependency update is no longer needed on the base branch.\n\n"
    "_Closed by the Seizu dependency-update workflow._"
)


async def _close(row: RemediationPullRequest, state: str, comment: str, detail: dict[str, Any]) -> bool:
    """Close a PR Seizu opened, recording the closure as Seizu's own first.

    The row moves before the PR does, so a later refresh never reads Seizu's
    own close as a maintainer declining the version; a failed close puts it back.
    """
    closed_at = _now()
    await report_store.update_remediation_pull_request(
        row.remediation_id, {"state": state, "closed_at": closed_at, **detail}
    )
    try:
        await github_checks.close_pull(row.repo, row.pr_number, comment)
    except Exception:
        logger.exception("could not close %s", row.pr_url)
        await report_store.update_remediation_pull_request(
            row.remediation_id, {"state": "open", "closed_at": None, "superseded_by": None}
        )
        return False
    await report_store.append_remediation_event(row.remediation_id, state, {"pr_url": row.pr_url, **detail})
    logger.info("Closed remediation pull request as %s", state, extra={"repo": row.repo, "pr_url": row.pr_url})
    return True


async def supersede(old_rows: list[RemediationPullRequest], replacement: RemediationPullRequest) -> list[str]:
    """Close each still-open row in ``old_rows`` with a link to ``replacement``.

    Returns the URLs it could not close; they stay open and tracked, and the
    next run that reaches the package tries again.
    """
    failed: list[str] = []
    for row in old_rows:
        if row.remediation_id == replacement.remediation_id or row.state != "open":
            continue
        closed = await _close(
            row,
            "superseded",
            _superseded_comment(row.package, replacement),
            {"superseded_by": replacement.remediation_id},
        )
        if not closed:
            failed.append(row.pr_url)
    return failed


async def close_unneeded(row: RemediationPullRequest) -> bool:
    """Close an open PR whose vulnerability the graph no longer shows."""
    return await _close(row, "unneeded", _UNNEEDED_COMMENT, {})


# --- Follow-up ------------------------------------------------------------------


async def find(repo: str, pr_url: str) -> RemediationPullRequest | None:
    pr_number = github_checks.parse_pr_number(pr_url)
    if pr_number is None:
        return None
    return await report_store.find_remediation_pull_request(github_host(), repo, pr_number)


async def observe_ci(row: RemediationPullRequest, status: PrCiStatusResult) -> RemediationPullRequest:
    """Record a classified check-suite observation, and any merge or close it carries."""
    observed = {"merged": "merged", "closed": "closed"}.get(status.state, "open")
    changes: dict[str, Any] = {"reconciled_at": _now()}
    if status.head_sha:
        changes["head_sha"] = status.head_sha
    if observed == "open":
        changes["ci_state"] = status.state
        if status.mergeable_state:
            changes["mergeable_state"] = status.mergeable_state
    updated = await _transition(row, observed, **changes)
    if observed == "open" and status.state in ("success", "failure") and status.state != row.ci_state:
        await report_store.append_remediation_event(
            row.remediation_id,
            f"ci_{status.state}",
            {"head_sha": status.head_sha, "failing": [check.name for check in status.failing]},
        )
    return updated


#: Validation verdicts for open-vulnerability queries, by query text: None
#: when the query is read-only and valid, else why not. Bounded; a query
#: changes only when a workflow is edited.
_QUERY_VERDICTS: dict[str, str | None] = {}
_QUERY_VERDICTS_MAX = 128


async def _query_problem(cypher: str) -> str | None:
    if cypher in _QUERY_VERDICTS:
        return _QUERY_VERDICTS[cypher]
    from reporting.services.query_validator import validate_query

    validation = await validate_query(cypher)
    problem = "; ".join(str(error) for error in validation.errors) if validation.has_errors else None
    if len(_QUERY_VERDICTS) >= _QUERY_VERDICTS_MAX:
        _QUERY_VERDICTS.clear()
    _QUERY_VERDICTS[cypher] = problem
    return problem


async def vulnerability_still_open(row: RemediationPullRequest) -> bool | None:
    """Ask the graph whether ``row``'s package still has open vulnerabilities in its repository.

    Runs the row's ``open_vulnerabilities_cypher`` -- the query of the workflow
    activity that recorded it -- with ``$repo``, ``$package`` and
    ``$ecosystem``, once it passes the read-only query validator. True or False
    from its first row's first value (a count, or a boolean); None -- unknown,
    so nothing is closed -- when the row has no query, the query is not valid
    read-only Cypher, returns no row, or fails.
    """
    cypher = row.open_vulnerabilities_cypher.strip()
    if not cypher:
        return None
    from reporting.services.reporting_neo4j import run_query_with_retry

    try:
        if (problem := await _query_problem(cypher)) is not None:
            logger.warning("open-vulnerability query for %s is not valid: %s", row.pr_url, problem)
            return None
        records = await run_query_with_retry(
            cypher, {"repo": row.repo, "package": row.package, "ecosystem": row.ecosystem}
        )
    except Exception:
        logger.warning("open-vulnerability query failed for %s", row.pr_url, exc_info=True)
        return None
    if not records:
        return None
    value = records[0][0]
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value > 0
    return None


def is_terminal(row: RemediationPullRequest) -> bool:
    return row.state in TERMINAL_STATES
