"""The Temporal Schedule that drives graph sync; it exists while ``GRAPH_SYNC_ENABLED`` is set."""

from temporalio.client import Client, Schedule

from reporting import settings
from reporting.services.fixed_schedules import interval_schedule, reconcile_fixed_schedule
from reporting.temporal_workflows.graph_sync import SCHEDULE_ID, WORKFLOW_ID, WORKFLOW_TYPE


def build_schedule() -> Schedule:
    return interval_schedule(WORKFLOW_TYPE, WORKFLOW_ID, settings.GRAPH_SYNC_INTERVAL_SECONDS)


async def reconcile(client: Client | None = None) -> None:
    schedule = build_schedule() if settings.GRAPH_SYNC_ENABLED else None
    await reconcile_fixed_schedule(SCHEDULE_ID, schedule, "graph sync", client)
