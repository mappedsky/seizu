"""The Temporal Schedule that drives graph sync; it exists while ``GRAPH_SYNC_ENABLED`` is set."""

import logging

from temporalio.client import Client, Schedule

from reporting import settings
from reporting.services.fixed_schedules import interval_schedule, reconcile_fixed_schedule
from reporting.services.graph_sync import neo4j_client
from reporting.temporal_workflows.graph_sync import SCHEDULE_ID, WORKFLOW_ID, WORKFLOW_TYPE

logger = logging.getLogger(__name__)


def build_schedule() -> Schedule:
    return interval_schedule(WORKFLOW_TYPE, WORKFLOW_ID, settings.GRAPH_SYNC_INTERVAL_SECONDS)


async def reconcile(client: Client | None = None) -> None:
    if settings.GRAPH_SYNC_ENABLED:
        try:
            neo4j_client.resolve_auth()
        except neo4j_client.GraphSyncConfigurationError as exc:
            # Every pass would stop at the same check; say so once, at startup.
            logger.error("graph sync cannot run: %s", exc)
    schedule = build_schedule() if settings.GRAPH_SYNC_ENABLED else None
    await reconcile_fixed_schedule(SCHEDULE_ID, schedule, "graph sync", client)
