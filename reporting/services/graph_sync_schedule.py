"""The Temporal Schedule that drives graph sync.

A fixture of the deployment like the session reap schedule: one Schedule with a
fixed id, derived from settings, reconciled by every worker replica at startup
because doing so is idempotent. It exists while ``GRAPH_SYNC_ENABLED`` is set.
"""

import logging
from datetime import timedelta

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleState,
    ScheduleUpdate,
)
from temporalio.common import RetryPolicy

from reporting import settings
from reporting.temporal_workflows.graph_sync import SCHEDULE_ID, WORKFLOW_ID, WORKFLOW_TYPE

logger = logging.getLogger(__name__)


def build_schedule() -> Schedule:
    return Schedule(
        action=ScheduleActionStartWorkflow(
            WORKFLOW_TYPE,
            id=WORKFLOW_ID,
            task_queue=settings.TEMPORAL_TASK_QUEUE,
            retry_policy=RetryPolicy(maximum_attempts=1),
        ),
        spec=ScheduleSpec(
            intervals=[ScheduleIntervalSpec(every=timedelta(seconds=max(1, settings.GRAPH_SYNC_INTERVAL_SECONDS)))],
        ),
        policy=SchedulePolicy(
            # A pass still running when the next is due (a first backfill) is
            # not stacked behind: the outbox keeps whatever it did not reach.
            overlap=ScheduleOverlapPolicy.SKIP,
            catchup_window=timedelta(minutes=5),
            pause_on_failure=False,
        ),
        state=ScheduleState(note="Managed by Seizu"),
    )


async def reconcile(client: Client | None = None) -> None:
    """Create or update the sync's Schedule; delete it when graph sync is off.

    Best effort: a worker that cannot reach Temporal must still start and serve
    workflows. The next replica to boot, or the next restart, reconciles again.
    """
    from reporting.services.schedule_reconciler import get_client

    try:
        temporal = client or await get_client()
    except Exception:
        logger.warning("could not reach Temporal to reconcile the graph sync schedule", exc_info=True)
        return
    handle = temporal.get_schedule_handle(SCHEDULE_ID)
    if not settings.GRAPH_SYNC_ENABLED:
        try:
            await handle.delete()
            logger.info("Graph sync is disabled; removed its schedule")
        except Exception:
            logger.debug("no graph sync schedule to remove", exc_info=True)
        return
    schedule = build_schedule()
    try:
        await temporal.create_schedule(SCHEDULE_ID, schedule)
        logger.info("Graph sync schedule created", extra={"interval_seconds": settings.GRAPH_SYNC_INTERVAL_SECONDS})
    except ScheduleAlreadyRunningError:
        try:
            await handle.update(lambda _input: ScheduleUpdate(schedule=schedule))
        except Exception:
            logger.warning("could not update the graph sync schedule", exc_info=True)
    except Exception:
        logger.warning("could not create the graph sync schedule", exc_info=True)
