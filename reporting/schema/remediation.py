"""Records of what CVE remediation created on GitHub: forks, pull requests, events.

The report store holds these so the ``cve_dependency_remediation`` workflow and
its reconciliation schedule can own the lifecycle of what they opened, rather
than rediscovering it from branch-name conventions on every run (WF-012).

CVE identifiers live here and nowhere public: PR titles, bodies, branches and
comments never name one.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

#: ``open`` until GitHub reports it merged or closed. ``superseded`` and
#: ``unneeded`` are closures Seizu made itself (a newer PR replaced it, or the
#: graph shows the vulnerability gone); ``closed`` is a closure Seizu did not
#: make, which it treats as a maintainer declining that version.
RemediationPullRequestState = Literal["open", "merged", "closed", "superseded", "unneeded"]

#: How a listing of tracked pull requests is ordered.
RemediationPullRequestOrder = Literal["newest", "least_recently_reconciled"]

#: The states a row leaves only by being opened again.
TERMINAL_STATES: frozenset[str] = frozenset({"merged", "closed", "superseded", "unneeded"})


class RemediationFork(BaseModel):
    """The one fork Seizu pushes to for a target repository and fork owner."""

    github_host: str
    repo: str
    fork_owner: str
    fork_full_name: str
    fork_github_id: int | None = None
    created_at: str
    verified_at: str


class RemediationPullRequest(BaseModel):
    """One pull request Seizu opened (or found already open) for a dependency."""

    remediation_id: str
    github_host: str
    repo: str
    pr_number: int
    pr_url: str
    pr_node_id: str = ""
    base_branch: str = ""
    head_repo: str = ""
    head_branch: str = ""
    ecosystem: str = ""
    package: str
    from_version: str | None = None
    to_version: str | None = None
    cve_ids: list[str] = Field(default_factory=list)
    state: RemediationPullRequestState = "open"
    head_sha: str = ""
    # Last classified check-suite state (PrCiStatusResult.state) and GitHub's
    # mergeable_state, as of the last observation.
    ci_state: str = ""
    mergeable_state: str = ""
    # Coding-agent CI-fix runs spent on this PR, across every workflow run and
    # reconciliation pass, and the head they were last spent on.
    ci_fix_attempts: int = 0
    ci_fix_head_sha: str = ""
    # Coding-agent merge-conflict resolutions spent on this PR, and the base
    # branch commit the last rebase of either kind was made onto.
    conflict_fix_attempts: int = 0
    rebased_onto_sha: str = ""
    # The base-branch commit a reconciliation pass last settled the PR against;
    # a base head that differs makes the next base poll revisit it.
    base_sha_seen: str = ""
    creator_user_id: str = ""
    scheduled_query_id: str = ""
    workflow_id: str = ""
    workflow_run_id: str = ""
    activity_id: str = ""
    # The recording run's read-only query for whether the PR is still needed;
    # "" never closes it as unneeded.
    open_vulnerabilities_cypher: str = ""
    superseded_by: str | None = None
    created_at: str
    updated_at: str
    closed_at: str | None = None
    #: When a reconciliation pass last visited the row, or the in-run watch
    #: last observed its CI; passes visit the oldest first.
    reconciled_at: str | None = None
    #: When the run that opened the PR stopped watching its CI; None while it
    #: may still be watching, or when it ended without saying so.
    run_watch_ended_at: str | None = None


class RemediationEvent(BaseModel):
    """One append-only lifecycle entry for a tracked pull request."""

    event_id: str
    remediation_id: str
    kind: str
    detail: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class RemediationPullRequestList(BaseModel):
    pull_requests: list[RemediationPullRequest]


class RemediationPullRequestDetail(BaseModel):
    pull_request: RemediationPullRequest
    events: list[RemediationEvent]
