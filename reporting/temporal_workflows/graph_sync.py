"""The Temporal workflow behind graph sync.

A Schedule with a fixed workflow id and ``ScheduleOverlapPolicy.SKIP`` gives one
pass at a time across every worker replica, so two passes never apply the same
outbox rows concurrently (WF-015). The pass itself is an activity.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from reporting.temporal_workflows.activities import run_graph_sync_pass
    from reporting.temporal_workflows.shared import GraphSyncPassSummary

SCHEDULE_ID = "seizu-graph-sync"
WORKFLOW_ID = "seizu-graph-sync"
WORKFLOW_TYPE = "seizu_graph_sync"


@workflow.defn(name=WORKFLOW_TYPE)
class GraphSyncWorkflow:
    """One pass: drain a batch of the outbox, then reconcile due datasets."""

    @workflow.run
    async def run(self) -> GraphSyncPassSummary:
        return await workflow.execute_activity(
            run_graph_sync_pass,
            # Room for a first backfill of a large dataset.
            start_to_close_timeout=timedelta(minutes=30),
            # The next scheduled pass is the retry; the outbox keeps every row
            # this one did not finish.
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
