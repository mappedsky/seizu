"""The Temporal Schedule that makes graph sync passes singleton (WF-015)."""

from contextlib import ExitStack
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from temporalio.client import ScheduleAlreadyRunningError, ScheduleOverlapPolicy

from reporting.services import graph_sync_schedule
from reporting.temporal_workflows.graph_sync import SCHEDULE_ID, WORKFLOW_ID, WORKFLOW_TYPE


def _settings(**overrides: Any) -> ExitStack:
    values: dict[str, Any] = {
        "GRAPH_SYNC_ENABLED": True,
        "GRAPH_SYNC_INTERVAL_SECONDS": 30,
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
        await graph_sync_schedule.reconcile(client)

    schedule_id, schedule = client.create_schedule.await_args.args
    assert schedule_id == SCHEDULE_ID
    assert schedule.action.id == WORKFLOW_ID
    assert schedule.action.workflow == WORKFLOW_TYPE
    assert schedule.policy.overlap == ScheduleOverlapPolicy.SKIP
    assert schedule.spec.intervals[0].every == timedelta(seconds=30)


async def test_a_replica_that_finds_the_schedule_updates_it() -> None:
    client = _client()
    client.create_schedule = AsyncMock(side_effect=ScheduleAlreadyRunningError())
    with _settings():
        await graph_sync_schedule.reconcile(client)
    client.get_schedule_handle.return_value.update.assert_awaited_once()


async def test_turning_graph_sync_off_removes_the_schedule() -> None:
    client = _client()
    with _settings(GRAPH_SYNC_ENABLED=False):
        await graph_sync_schedule.reconcile(client)
    client.create_schedule.assert_not_awaited()
    client.get_schedule_handle.return_value.delete.assert_awaited_once()


async def test_an_unreachable_temporal_does_not_raise() -> None:
    with (
        _settings(),
        patch("reporting.services.schedule_reconciler.get_client", AsyncMock(side_effect=RuntimeError("down"))),
    ):
        await graph_sync_schedule.reconcile()
