"""The Temporal workflow behind remediation reconciliation.

A Schedule with a fixed id (like session reaping) revisits the open
remediation PRs Seizu tracks, after the run that opened each has ended: it
records merges, closes and CI state, closes PRs whose vulnerability is gone,
rebases PRs whose base branch has moved when that is needed to merge, resolves
merge conflicts, and resumes the CI-fix loop, each within the PR's recorded
budget (WF-006, WF-012). With base polling on, a pass visits only the PRs whose
base branch moved or whose full visit is due (WF-014).

Workflow code is deterministic; every GitHub, graph and store call is an
activity. PRs are visited one at a time, and fixes run one at a time, which
bounds concurrent coding-agent spend the way a remediation run does.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from reporting.temporal_workflows.activities import (
        plan_remediation_reconcile_pass,
        reconcile_remediation_pull_request,
        run_dependency_ci_fix,
        run_dependency_conflict_fix,
    )
    from reporting.temporal_workflows.shared import (
        RemediationReconcileOutcome,
        RemediationReconcileResult,
    )

#: Fixed ids: one schedule and one workflow id per deployment, by construction.
SCHEDULE_ID = "seizu-remediation-reconcile"
WORKFLOW_ID = "seizu-remediation-reconcile"
WORKFLOW_TYPE = "seizu_remediation_reconcile"


@workflow.defn(name=WORKFLOW_TYPE)
class RemediationReconcileWorkflow:
    """One pass over the open tracked remediation PRs it plans to visit."""

    @workflow.run
    async def run(self, fix_timeout_seconds: int = 1800) -> RemediationReconcileResult:
        planned = await workflow.execute_activity(
            plan_remediation_reconcile_pass,
            # One base-branch read per distinct branch, a few at a time.
            start_to_close_timeout=timedelta(seconds=300),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        result = RemediationReconcileResult(pull_requests_seen=len(planned))
        for visit in planned:
            remediation_id = visit.remediation_id
            try:
                outcome = await workflow.execute_activity(
                    reconcile_remediation_pull_request,
                    visit,
                    start_to_close_timeout=timedelta(seconds=180),
                    # Reads and idempotent state writes; closing an already
                    # closed PR is harmless, so a retry is safe here.
                    retry_policy=RetryPolicy(maximum_attempts=3),
                )
            except ActivityError as exc:
                result.failed += 1
                result.outcomes.append(RemediationReconcileOutcome(remediation_id=remediation_id, error=str(exc)))
                continue
            if outcome.state == "merged":
                result.merged += 1
            elif outcome.state == "closed":
                result.closed += 1
            elif outcome.state == "unneeded":
                result.unneeded += 1
            if outcome.rebased:
                result.rebased += 1
            if outcome.error:
                result.failed += 1
            if outcome.conflict_fix is not None:
                result.conflict_fixes_started += 1
                try:
                    conflict = await workflow.execute_activity(
                        run_dependency_conflict_fix,
                        outcome.conflict_fix,
                        start_to_close_timeout=timedelta(seconds=fix_timeout_seconds + 60),
                        heartbeat_timeout=timedelta(seconds=300),
                        # Never auto-repeat a coding-agent session; the PR's
                        # recorded budget already counts this attempt.
                        retry_policy=RetryPolicy(maximum_attempts=1),
                    )
                    if conflict.error:
                        result.failed += 1
                        outcome.error = f"conflict fix failed: {conflict.error}"
                except ActivityError as exc:
                    result.failed += 1
                    outcome.error = f"conflict fix failed: {exc}"
                outcome.conflict_fix = None
            if outcome.fix is not None:
                result.fixes_started += 1
                try:
                    await workflow.execute_activity(
                        run_dependency_ci_fix,
                        outcome.fix,
                        start_to_close_timeout=timedelta(seconds=fix_timeout_seconds + 60),
                        heartbeat_timeout=timedelta(seconds=300),
                        # Never auto-repeat a coding-agent session; the PR's
                        # recorded budget already counts this attempt.
                        retry_policy=RetryPolicy(maximum_attempts=1),
                    )
                except ActivityError as exc:
                    result.failed += 1
                    outcome.error = f"CI fix failed: {exc}"
                # The pushed fix's CI is the next pass's observation, not this one's.
                outcome.fix = None
            result.outcomes.append(outcome)
        return result
