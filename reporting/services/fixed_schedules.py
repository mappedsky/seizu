"""Temporal Schedules that are fixtures of the deployment.

Separate from :mod:`reporting.services.schedule_reconciler`, which reconciles
*user-defined* schedules from stored records. A fixture is one Schedule with a
fixed id, derived from settings, reconciled by every worker replica at startup
because doing so is idempotent. Each job's module decides whether it is on and
how often it runs; this module owns the shape and the create/update/delete flow.
"""

import logging
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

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

logger = logging.getLogger(__name__)


def interval_schedule(
    workflow_type: str,
    workflow_id: str,
    every_seconds: int,
    args: Sequence[Any] = (),
) -> Schedule:
    """A Schedule starting ``workflow_type`` every ``every_seconds``, one run at a time.

    SKIP, not BUFFER_ONE: a run that outlasts its interval has more work than one
    run can do, and queueing another behind it only repeats the same backlog. The
    next tick picks up whatever is left. A run is never retried; the next tick is
    its retry.
    """
    return Schedule(
        action=ScheduleActionStartWorkflow(
            workflow_type,
            args=list(args),
            id=workflow_id,
            task_queue=settings.TEMPORAL_TASK_QUEUE,
            retry_policy=RetryPolicy(maximum_attempts=1),
        ),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(seconds=max(1, every_seconds)))]),
        policy=SchedulePolicy(
            overlap=ScheduleOverlapPolicy.SKIP,
            catchup_window=timedelta(minutes=5),
            pause_on_failure=False,
        ),
        state=ScheduleState(note="Managed by Seizu"),
    )


async def reconcile_fixed_schedule(
    schedule_id: str,
    schedule: Schedule | None,
    job: str,
    client: Client | None = None,
) -> None:
    """Create or update ``schedule``; delete the Schedule when it is ``None`` (the job is off).

    Best effort, never raising: this runs during worker startup, before the
    worker serves anything, so a transient schedule-API failure must not trade
    every workflow in the deployment for one housekeeping job. The next replica
    to boot, or the next restart, reconciles again.
    """
    from reporting.services.schedule_reconciler import get_client

    try:
        temporal = client or await get_client()
    except Exception:
        logger.warning("could not reach Temporal to reconcile the %s schedule", job, exc_info=True)
        return
    handle = temporal.get_schedule_handle(schedule_id)
    if schedule is None:
        # Delete rather than pause: the setting is off, and a paused schedule
        # left behind reads as "something disabled this by hand".
        try:
            await handle.delete()
            logger.info("%s is off; removed its schedule", job)
        except Exception:
            logger.debug("no %s schedule to remove", job, exc_info=True)
        return
    try:
        await temporal.create_schedule(schedule_id, schedule)
        logger.info("%s schedule created", job)
    except ScheduleAlreadyRunningError:
        # Every replica after the first reaches this, and settings may have
        # changed since the schedule was created; updating is how an interval
        # change takes effect without an operator touching Temporal.
        try:
            await handle.update(lambda _input: ScheduleUpdate(schedule=schedule))
        except Exception:
            logger.warning("could not update the %s schedule", job, exc_info=True)
    except Exception:
        logger.warning("could not create the %s schedule", job, exc_info=True)
