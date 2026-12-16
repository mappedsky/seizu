"""Read-only API over the forks-and-PRs record CVE remediation keeps (WF-012).

The answer to "which remediation PRs are open, for which repositories and
packages, and in what state". Rows carry the CVE ids a PR addresses, which
appear nowhere public, so reading them takes ``workflows:read``.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from reporting.authnz import CurrentUser, require_permission
from reporting.authnz.permissions import Permission
from reporting.schema.remediation import RemediationPullRequestDetail, RemediationPullRequestList
from reporting.services import report_store

router = APIRouter()

_State = Literal["open", "merged", "closed", "superseded", "unneeded"]


@router.get("/api/v1/remediation/pull-requests", response_model=RemediationPullRequestList)
async def list_remediation_pull_requests(
    state: list[_State] | None = Query(default=None, description="Only rows in these states."),
    repo: str | None = Query(default=None, description="Target repository, owner/name."),
    package: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    current: CurrentUser = Depends(require_permission(Permission.WORKFLOWS_READ)),
) -> RemediationPullRequestList:
    """List tracked remediation pull requests, newest first."""
    rows = await report_store.list_remediation_pull_requests(
        repo=repo, package=package, states=list(state) if state else None, limit=limit
    )
    return RemediationPullRequestList(pull_requests=rows)


@router.get("/api/v1/remediation/pull-requests/{remediation_id}", response_model=RemediationPullRequestDetail)
async def get_remediation_pull_request(
    remediation_id: str,
    current: CurrentUser = Depends(require_permission(Permission.WORKFLOWS_READ)),
) -> RemediationPullRequestDetail:
    """One tracked pull request with its lifecycle events, oldest first."""
    row = await report_store.get_remediation_pull_request(remediation_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Remediation pull request not found")
    events = await report_store.list_remediation_events(remediation_id)
    return RemediationPullRequestDetail(pull_request=row, events=events)
