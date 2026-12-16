"""The remediation reconciliation pass (WF-012)."""

from typing import Any

from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from reporting.temporal_workflows.remediation_reconcile import WORKFLOW_TYPE, RemediationReconcileWorkflow
from reporting.temporal_workflows.shared import (
    CiFixInput,
    CiFixResult,
    ConflictFixInput,
    ConflictFixResult,
    PrCiCheck,
    RemediationReconcileInput,
    RemediationReconcileOutcome,
)


def _fix_input(remediation_id: str) -> CiFixInput:
    return CiFixInput(
        repo="org/app",
        package="requests",
        pr_url=f"https://github.com/org/app/pull/{remediation_id}",
        base_branch="main",
        branch_name="seizu/dependency-update/pip-requests-2.32.4",
        failing=[PrCiCheck(name="tests")],
        creator_user_id="user-1",
        scheduled_query_id="sq-1",
        head_sha="abc",
    )


def _conflict_input(remediation_id: str) -> ConflictFixInput:
    return ConflictFixInput(
        remediation_id=remediation_id,
        repo="org/app",
        package="requests",
        pr_url=f"https://github.com/org/app/pull/{remediation_id}",
        base_branch="main",
        creator_user_id="user-1",
        scheduled_query_id="sq-1",
        head_sha="a" * 40,
    )


async def _run(
    outcomes: dict[str, Any], *, fix_raises: bool = False, conflict_error: str | None = None
) -> tuple[dict[str, Any], list[Any]]:
    fixes: list[Any] = []
    visits: list[RemediationReconcileInput] = []

    @activity.defn(name="plan_remediation_reconcile_pass")
    async def _plan() -> list[RemediationReconcileInput]:
        return [RemediationReconcileInput(remediation_id=key, base_sha=f"base-{key}") for key in outcomes]

    @activity.defn(name="reconcile_remediation_pull_request")
    async def _reconcile(inp: RemediationReconcileInput) -> RemediationReconcileOutcome:
        visits.append(inp)
        outcome = outcomes[inp.remediation_id]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    @activity.defn(name="run_dependency_ci_fix")
    async def _fix(inp: CiFixInput) -> CiFixResult:
        fixes.append(inp)
        if fix_raises:
            raise RuntimeError("agent failed")
        return CiFixResult(repo=inp.repo, package=inp.package, action="pushed")

    @activity.defn(name="run_dependency_conflict_fix")
    async def _conflict(inp: ConflictFixInput) -> ConflictFixResult:
        fixes.append(inp)
        if conflict_error:
            return ConflictFixResult(repo=inp.repo, package=inp.package, action="none", error=conflict_error)
        return ConflictFixResult(repo=inp.repo, package=inp.package, action="pushed")

    async with await WorkflowEnvironment.start_time_skipping() as env:
        async with Worker(
            env.client,
            task_queue="reconcile-q",
            workflows=[RemediationReconcileWorkflow],
            activities=[_plan, _reconcile, _fix, _conflict],
        ):
            result = await env.client.execute_workflow(WORKFLOW_TYPE, 60, id="reconcile-test", task_queue="reconcile-q")
    # Every planned visit reaches the reconcile activity with its polled base
    # (a failed visit is retried, so one may arrive more than once).
    distinct = list(dict.fromkeys((visit.remediation_id, visit.base_sha) for visit in visits))
    assert distinct == [(key, f"base-{key}") for key in outcomes]
    return result, fixes


async def test_a_pass_counts_what_it_found_and_runs_offered_fixes():
    result, fixes = await _run(
        {
            "a": RemediationReconcileOutcome(remediation_id="a", state="merged"),
            "b": RemediationReconcileOutcome(remediation_id="b", state="unneeded"),
            "c": RemediationReconcileOutcome(remediation_id="c", state="open", ci_state="failure", fix=_fix_input("c")),
            "d": RemediationReconcileOutcome(remediation_id="d", state="closed"),
        }
    )

    assert result["pull_requests_seen"] == 4
    assert (result["merged"], result["unneeded"], result["closed"]) == (1, 1, 1)
    assert result["fixes_started"] == 1
    assert result["failed"] == 0
    assert [fix.pr_url for fix in fixes] == ["https://github.com/org/app/pull/c"]
    # The fix input is not carried into history twice.
    assert all(outcome["fix"] is None for outcome in result["outcomes"])


async def test_one_failing_pr_does_not_stop_the_pass():
    result, fixes = await _run(
        {
            "a": RuntimeError("GitHub down"),
            "b": RemediationReconcileOutcome(remediation_id="b", state="open", fix=_fix_input("b")),
        },
        fix_raises=True,
    )

    assert result["pull_requests_seen"] == 2
    # One reconcile failure and one fix failure.
    assert result["failed"] == 2
    assert len(fixes) == 1  # never retried
    assert "CI fix failed" in result["outcomes"][1]["error"]


async def test_a_pass_counts_rebases_and_runs_offered_conflict_fixes():
    result, fixes = await _run(
        {
            "a": RemediationReconcileOutcome(remediation_id="a", state="open", rebased=True),
            "b": RemediationReconcileOutcome(remediation_id="b", state="open", conflict_fix=_conflict_input("b")),
        }
    )

    assert result["rebased"] == 1
    assert result["conflict_fixes_started"] == 1
    assert result["failed"] == 0
    assert [fix.remediation_id for fix in fixes] == ["b"]
    assert all(outcome["conflict_fix"] is None for outcome in result["outcomes"])


async def test_a_conflict_fix_that_pushes_nothing_is_a_failure():
    result, fixes = await _run(
        {"b": RemediationReconcileOutcome(remediation_id="b", state="open", conflict_fix=_conflict_input("b"))},
        conflict_error="extract phase: the coding agent left merge conflicts unresolved",
    )

    assert len(fixes) == 1
    assert result["failed"] == 1
    assert "left merge conflicts unresolved" in result["outcomes"][0]["error"]
