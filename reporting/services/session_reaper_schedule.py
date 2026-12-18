"""The Temporal Schedule that drives session reaping; it exists while reaping is configured."""

from temporalio.client import Client, Schedule

from reporting import settings
from reporting.services import session_reaper
from reporting.services.fixed_schedules import interval_schedule, reconcile_fixed_schedule
from reporting.temporal_workflows.session_reap import SCHEDULE_ID, WORKFLOW_ID, WORKFLOW_TYPE


def build_schedule() -> Schedule:
    return interval_schedule(WORKFLOW_TYPE, WORKFLOW_ID, settings.CHAT_SESSION_REAP_INTERVAL_SECONDS)


async def reconcile(client: Client | None = None) -> None:
    """Create or update the sweep's Schedule; delete it when reaping is off."""
    schedule = build_schedule() if session_reaper.reaping_configured() else None
    await reconcile_fixed_schedule(SCHEDULE_ID, schedule, "session reap", client)
