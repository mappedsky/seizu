import asyncio
import logging

import pytest

from reporting.services import workflow_plugin_refresh
from reporting.workflow_plugins import API_VERSION, WorkflowPlugin


def _plugin(refresh, name: str = "example") -> WorkflowPlugin:
    return WorkflowPlugin(name=name, api_version=API_VERSION, workflows=(), refresh=refresh, refresh_seconds=300)


@pytest.fixture
def sleeps(mocker):
    """Records each delay and yields instead of sleeping."""
    recorded: list[float] = []
    real_sleep = asyncio.sleep

    async def _sleep(seconds: float) -> None:
        recorded.append(seconds)
        await real_sleep(0)

    mocker.patch.object(workflow_plugin_refresh.asyncio, "sleep", _sleep)
    return recorded


async def _run_until(condition) -> None:
    task = asyncio.create_task(workflow_plugin_refresh.run())
    try:
        async with asyncio.timeout(5):
            while not condition():
                await asyncio.wait({task}, timeout=0.001)
                assert not task.done()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_returns_when_no_plugin_refreshes(mocker):
    mocker.patch.object(workflow_plugin_refresh, "workflow_plugins", return_value=(_plugin(None),))
    await asyncio.wait_for(workflow_plugin_refresh.run(), timeout=1)


async def test_hook_gets_the_host_and_repeats_on_its_interval(mocker, sleeps):
    hosts = []

    async def refresh(host):
        hosts.append(host)

    mocker.patch("reporting.settings.TEMPORAL_TASK_QUEUE", "queue-1")
    mocker.patch.object(workflow_plugin_refresh, "workflow_plugins", return_value=(_plugin(refresh),))
    await _run_until(lambda: len(hosts) >= 2)
    assert hosts[0].task_queue == "queue-1"
    assert sleeps[0] == 300


async def test_a_failure_is_retried_sooner_and_warned_about_once(mocker, sleeps, caplog):
    calls = {"bad": 0, "good": 0}

    async def bad(host):
        calls["bad"] += 1
        raise RuntimeError("worker is down")

    async def good(host):
        calls["good"] += 1

    mocker.patch.object(
        workflow_plugin_refresh, "workflow_plugins", return_value=(_plugin(bad, "bad"), _plugin(good, "good"))
    )
    with caplog.at_level(logging.WARNING, logger=workflow_plugin_refresh.logger.name):
        await _run_until(lambda: calls["bad"] >= 3 and calls["good"] >= 3)
    assert 30 in sleeps
    warnings = [record for record in caplog.records if record.name == workflow_plugin_refresh.logger.name]
    assert [record.plugin for record in warnings] == ["bad"]
