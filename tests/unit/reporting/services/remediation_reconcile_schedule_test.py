"""The Temporal Schedule that drives remediation reconciliation (WF-012)."""

from contextlib import ExitStack
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from temporalio.client import ScheduleAlreadyRunningError, ScheduleOverlapPolicy

from reporting.services import remediation_reconcile_schedule
from reporting.temporal_workflows.remediation_reconcile import SCHEDULE_ID, WORKFLOW_ID, WORKFLOW_TYPE


def _settings(**overrides: Any) -> ExitStack:
    values: dict[str, Any] = {
        "REMEDIATION_GITHUB_TOKEN": "ghp_token",
        "REMEDIATION_RECONCILE_INTERVAL_SECONDS": 3_600,
        "REMEDIATION_BASE_POLL_INTERVAL_SECONDS": 0,
        "REMEDIATION_TIMEOUT_SECONDS": 1_800,
        "TEMPORAL_TASK_QUEUE": "seizu-workflows",
    }
    values.update(overrides)
    stack = ExitStack()
    for name, value in values.items():
        stack.enter_context(patch(f"reporting.settings.{name}", value))
    return stack


def _client() -> MagicMock:
    client = MagicMock()
    client.create_schedule = AsyncMock()
    handle = MagicMock()
    handle.update = AsyncMock()
    handle.delete = AsyncMock()
    client.get_schedule_handle = MagicMock(return_value=handle)
    return client


async def test_the_schedule_has_one_fixed_id_and_skips_overlap() -> None:
    client = _client()
    with _settings():
        await remediation_reconcile_schedule.reconcile(client)

    schedule_id, schedule = client.create_schedule.await_args.args
    assert schedule_id == SCHEDULE_ID
    assert schedule.action.id == WORKFLOW_ID
    assert schedule.action.workflow == WORKFLOW_TYPE
    assert schedule.action.args == [1_800]
    assert schedule.policy.overlap == ScheduleOverlapPolicy.SKIP
    assert schedule.spec.intervals[0].every == timedelta(seconds=3_600)


async def test_base_polling_runs_passes_at_the_poll_interval() -> None:
    for poll, every in ((300, 300), (0, 3_600), (3_600, 3_600), (7_200, 3_600)):
        client = _client()
        with _settings(REMEDIATION_BASE_POLL_INTERVAL_SECONDS=poll):
            await remediation_reconcile_schedule.reconcile(client)

        _schedule_id, schedule = client.create_schedule.await_args.args
        assert schedule.spec.intervals[0].every == timedelta(seconds=every), poll


async def test_a_replica_that_finds_the_schedule_updates_it() -> None:
    client = _client()
    client.create_schedule = AsyncMock(side_effect=ScheduleAlreadyRunningError())
    with _settings():
        await remediation_reconcile_schedule.reconcile(client)

    client.get_schedule_handle.return_value.update.assert_awaited_once()


async def test_no_token_or_a_zero_interval_removes_the_schedule() -> None:
    for overrides in (
        {"REMEDIATION_GITHUB_TOKEN": ""},
        {"REMEDIATION_RECONCILE_INTERVAL_SECONDS": 0},
        # Base polling does not keep a schedule the full interval removed.
        {"REMEDIATION_RECONCILE_INTERVAL_SECONDS": 0, "REMEDIATION_BASE_POLL_INTERVAL_SECONDS": 300},
    ):
        client = _client()
        client.get_schedule_handle.return_value.delete = AsyncMock(side_effect=RuntimeError("not found"))
        with _settings(**overrides):
            await remediation_reconcile_schedule.reconcile(client)

        client.create_schedule.assert_not_awaited()
        client.get_schedule_handle.return_value.delete.assert_awaited_once()


async def test_a_schedule_api_failure_does_not_raise() -> None:
    client = _client()
    client.create_schedule = AsyncMock(side_effect=RuntimeError("unavailable"))
    with _settings():
        await remediation_reconcile_schedule.reconcile(client)
