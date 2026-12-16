"""The Temporal Schedule that drives remediation reconciliation.

A fixture of the deployment like the session reap schedule: one Schedule with
a fixed id, derived from settings, reconciled by every worker replica at
startup because doing so is idempotent. It exists while
``REMEDIATION_GITHUB_TOKEN`` is set and ``REMEDIATION_RECONCILE_INTERVAL_SECONDS``
is positive, and fires every ``REMEDIATION_BASE_POLL_INTERVAL_SECONDS`` while
base polling is on, else every ``REMEDIATION_RECONCILE_INTERVAL_SECONDS``.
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
from reporting.services import remediation_tracking
from reporting.temporal_workflows.remediation_reconcile import SCHEDULE_ID, WORKFLOW_ID, WORKFLOW_TYPE

logger = logging.getLogger(__name__)


def reconciling_configured() -> bool:
    return bool(settings.REMEDIATION_GITHUB_TOKEN) and settings.REMEDIATION_RECONCILE_INTERVAL_SECONDS > 0


def build_schedule() -> Schedule:
    return Schedule(
        action=ScheduleActionStartWorkflow(
            WORKFLOW_TYPE,
            args=[settings.REMEDIATION_TIMEOUT_SECONDS],
            id=WORKFLOW_ID,
            task_queue=settings.TEMPORAL_TASK_QUEUE,
            retry_policy=RetryPolicy(maximum_attempts=1),
        ),
        spec=ScheduleSpec(
            intervals=[ScheduleIntervalSpec(every=timedelta(seconds=remediation_tracking.pass_interval_seconds()))],
        ),
        policy=SchedulePolicy(
            # A pass that outruns its interval (a long CI fix) is not stacked
            # behind: the next tick sees whatever it did not reach.
            overlap=ScheduleOverlapPolicy.SKIP,
            catchup_window=timedelta(minutes=5),
            pause_on_failure=False,
        ),
        state=ScheduleState(note="Managed by Seizu"),
    )


async def reconcile(client: Client | None = None) -> None:
    """Create or update the pass's Schedule; delete it when reconciliation is off.

    Best effort: a worker that cannot reach Temporal must still start and serve
    workflows. The next replica to boot, or the next restart, reconciles again.
    """
    from reporting.services.schedule_reconciler import get_client

    try:
        temporal = client or await get_client()
    except Exception:
        logger.warning("could not reach Temporal to reconcile the remediation reconcile schedule", exc_info=True)
        return
    handle = temporal.get_schedule_handle(SCHEDULE_ID)
    if not reconciling_configured():
        try:
            await handle.delete()
            logger.info("Remediation reconciliation is off; removed its schedule")
        except Exception:
            logger.debug("no remediation reconcile schedule to remove", exc_info=True)
        return
    schedule = build_schedule()
    try:
        await temporal.create_schedule(SCHEDULE_ID, schedule)
        logger.info(
            "Remediation reconcile schedule created",
            extra={"interval_seconds": remediation_tracking.pass_interval_seconds()},
        )
    except ScheduleAlreadyRunningError:
        try:
            await handle.update(lambda _input: ScheduleUpdate(schedule=schedule))
        except Exception:
            logger.warning("could not update the remediation reconcile schedule", exc_info=True)
    except Exception:
        logger.warning("could not create the remediation reconcile schedule", exc_info=True)
