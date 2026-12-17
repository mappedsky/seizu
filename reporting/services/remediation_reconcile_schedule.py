"""The Temporal Schedule that drives remediation reconciliation.

A fixture of the deployment like the session reap schedule: one Schedule with
a fixed id, derived from settings, reconciled by every worker replica at
startup because doing so is idempotent. It exists while
``REMEDIATION_GITHUB_TOKEN`` is set and ``REMEDIATION_RECONCILE_INTERVAL_SECONDS``
is positive, and fires every ``REMEDIATION_BASE_POLL_INTERVAL_SECONDS`` while
base polling is on, else every ``REMEDIATION_RECONCILE_INTERVAL_SECONDS``.
"""

from temporalio.client import Client, Schedule

from reporting import settings
from reporting.services import remediation_tracking
from reporting.services.fixed_schedules import interval_schedule, reconcile_fixed_schedule
from reporting.temporal_workflows.remediation_reconcile import SCHEDULE_ID, WORKFLOW_ID, WORKFLOW_TYPE


def reconciling_configured() -> bool:
    return bool(settings.REMEDIATION_GITHUB_TOKEN) and settings.REMEDIATION_RECONCILE_INTERVAL_SECONDS > 0


def build_schedule() -> Schedule:
    return interval_schedule(
        WORKFLOW_TYPE,
        WORKFLOW_ID,
        remediation_tracking.pass_interval_seconds(),
        args=[settings.REMEDIATION_TIMEOUT_SECONDS],
    )


async def reconcile(client: Client | None = None) -> None:
    """Create or update the pass's Schedule; delete it when reconciliation is off."""
    schedule = build_schedule() if reconciling_configured() else None
    await reconcile_fixed_schedule(SCHEDULE_ID, schedule, "remediation reconcile", client)
