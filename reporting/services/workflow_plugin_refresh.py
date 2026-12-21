"""Runs workflow plugins' ``refresh`` hooks in the background."""

import asyncio
import logging

from reporting import settings
from reporting.temporal_workflows.plugin_loader import workflow_plugins
from reporting.workflow_plugins import WorkflowPlugin, WorkflowPluginHost

logger = logging.getLogger(__name__)

_MIN_INTERVAL_SECONDS = 5.0
# A failing hook is retried sooner than its interval: at startup what it needs
# is often still starting too.
_RETRY_SECONDS = 30.0
_TIMEOUT_SECONDS = 120.0


def _host() -> WorkflowPluginHost:
    from reporting.services.schedule_reconciler import get_client

    return WorkflowPluginHost(temporal_client=get_client, task_queue=settings.TEMPORAL_TASK_QUEUE)


async def _refresh_loop(plugin: WorkflowPlugin, host: WorkflowPluginHost) -> None:
    assert plugin.refresh is not None  # run() selects plugins with a hook
    interval = max(_MIN_INTERVAL_SECONDS, plugin.refresh_seconds)
    failing = False
    while True:
        delay = interval
        try:
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                await plugin.refresh(host)
            failing = False
        except Exception as exc:
            delay = min(interval, _RETRY_SECONDS)
            # Once per outage: a deployment may run for months without what an
            # installed plugin looks for.
            logger.log(
                logging.DEBUG if failing else logging.WARNING,
                "Workflow plugin refresh failed; retrying in the background",
                extra={"plugin": plugin.name, "error": f"{type(exc).__name__}: {exc}"},
            )
            failing = True
        await asyncio.sleep(delay)


async def run() -> None:
    """Refresh every plugin that asks for it until cancelled."""
    refreshing = [plugin for plugin in workflow_plugins() if plugin.refresh is not None]
    if not refreshing:
        return
    host = _host()
    async with asyncio.TaskGroup() as group:
        for plugin in refreshing:
            group.create_task(_refresh_loop(plugin, host), name=f"workflow-plugin-refresh:{plugin.name}")
