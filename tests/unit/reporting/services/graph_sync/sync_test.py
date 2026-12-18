"""A graph sync pass: what it writes, deletes, discards, retries and gives up on."""

from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import neo4j.exceptions
import pytest

from reporting.schema.graph_sync import GraphSyncDatasetState, GraphSyncEvent, ReportGraphMetadata
from reporting.services.graph_sync import sync

_NOW = "2026-01-01T00:00:00+00:00"


def _event(event_id: int, entity_type: str, entity_id: str, attempts: int = 0) -> GraphSyncEvent:
    return GraphSyncEvent(
        event_id=event_id, entity_type=entity_type, entity_id=entity_id, attempts=attempts, created_at=_NOW
    )


def _state(dataset: str, enabled: bool = True, reconciled: str | None = None) -> GraphSyncDatasetState:
    # Recently reconciled by default, so a pass does only what its events ask.
    return GraphSyncDatasetState(
        dataset=dataset,
        enabled=enabled,
        last_reconciled_at=reconciled or datetime.now(tz=UTC).isoformat(),
    )


def _report(report_id: str = "r1", scope: str = "public") -> ReportGraphMetadata:
    return ReportGraphMetadata(
        report_id=report_id, name="R", version=1, version_saved_at=_NOW, scope=scope, space_id=None
    )


class _Fixture:
    def __init__(self, stack: ExitStack, events: list[GraphSyncEvent], states: list[GraphSyncDatasetState]):
        self.store: dict[str, AsyncMock] = {}
        self.graph: dict[str, AsyncMock] = {}
        store_returns: dict[str, Any] = {
            "list_graph_sync_events": events,
            "list_graph_sync_datasets": states,
            "get_public_report_graph_metadata": _report(),
            "get_space": None,
            "get_subspace": None,
            "list_public_report_graph_metadata": [],
            "list_spaces": [],
            "list_all_subspaces": [],
        }
        for name in (
            *store_returns,
            "delete_graph_sync_events",
            "fail_graph_sync_events",
            "record_graph_sync_reconcile",
        ):
            self.store[name] = stack.enter_context(
                patch(f"reporting.services.report_store.{name}", AsyncMock(return_value=store_returns.get(name)))
            )
        for name in (
            "ensure_schema",
            "upsert_report",
            "delete_report",
            "upsert_space",
            "delete_space",
            "upsert_subspace",
            "delete_subspace",
            "purge",
            "upsert_instance",
            "delete_instance_if_empty",
        ):
            self.graph[name] = stack.enter_context(patch.object(sync.graph, name, AsyncMock()))
        self.graph["repair_links"] = stack.enter_context(
            patch.object(sync.graph, "repair_links", AsyncMock(return_value=0))
        )
        self.graph["list_synced"] = stack.enter_context(
            patch.object(sync.graph, "list_synced", AsyncMock(return_value={}))
        )


@pytest.fixture
def harness():
    stacks: list[ExitStack] = []

    def build(events: list[GraphSyncEvent], states: list[GraphSyncDatasetState], **settings: Any) -> _Fixture:
        stack = ExitStack()
        stacks.append(stack)
        values = {"GRAPH_SYNC_ENABLED": True, "GRAPH_SYNC_MAX_ATTEMPTS": 3, "GRAPH_SYNC_BATCH_SIZE": 50}
        values.update(settings)
        for name, value in values.items():
            stack.enter_context(patch(f"reporting.settings.{name}", value))
        stack.enter_context(patch.object(sync, "_schema_checked_at", None))
        return _Fixture(stack, events, states)

    yield build
    for stack in stacks:
        stack.close()


async def test_a_disabled_feature_does_nothing(harness):
    fx = harness([_event(1, "report", "r1")], [_state("reports")], GRAPH_SYNC_ENABLED=False)
    result = await sync.run_pass()
    assert result.aborted == "graph sync is disabled"
    fx.store["list_graph_sync_events"].assert_not_awaited()


async def test_a_public_report_change_is_written(harness):
    fx = harness([_event(1, "report", "r1"), _event(2, "report", "r1")], [_state("reports")])
    result = await sync.run_pass()
    fx.graph["upsert_report"].assert_awaited_once()
    assert fx.graph["upsert_report"].await_args.args[0].node_id == "r1"
    # Two rows for one report: one application, both rows removed.
    fx.store["delete_graph_sync_events"].assert_any_await([1, 2])
    assert result.events_applied == 2


async def test_a_report_made_private_is_deleted_not_refreshed(harness):
    fx = harness([_event(1, "report", "r1")], [_state("reports")])
    fx.store["get_public_report_graph_metadata"].return_value = _report(scope="private")
    await sync.run_pass()
    fx.graph["delete_report"].assert_awaited_once_with("r1")
    fx.graph["upsert_report"].assert_not_awaited()


async def test_a_deleted_report_is_deleted(harness):
    fx = harness([_event(1, "report", "r1")], [_state("reports")])
    fx.store["get_public_report_graph_metadata"].return_value = None
    await sync.run_pass()
    fx.graph["delete_report"].assert_awaited_once_with("r1")


@pytest.mark.parametrize("states", [[], [_state("reports", enabled=False)]])
async def test_changes_to_a_disabled_dataset_are_discarded(harness, states):
    fx = harness([_event(1, "report", "r1")], states)
    result = await sync.run_pass()
    fx.graph["upsert_report"].assert_not_awaited()
    fx.graph["delete_report"].assert_not_awaited()
    fx.store["delete_graph_sync_events"].assert_any_await([1])
    assert result.events_applied == 1


async def test_enabling_a_dataset_backfills_it_and_absorbs_its_entity_changes(harness):
    fx = harness([_event(1, "report", "r9"), _event(2, "dataset", "reports")], [_state("reports")])
    fx.store["list_public_report_graph_metadata"].return_value = [_report("r1"), _report("r2")]
    fx.graph["list_synced"].return_value = {"stale": "x"}
    result = await sync.run_pass()
    assert {c.args[0].node_id for c in fx.graph["upsert_report"].await_args_list} == {"r1", "r2"}
    fx.graph["delete_report"].assert_awaited_once_with("stale")
    # r9's own change is covered by the reconcile: not applied separately.
    fx.store["get_public_report_graph_metadata"].assert_not_awaited()
    assert sorted(fx.store["delete_graph_sync_events"].await_args_list[0].args[0]) == [1, 2]
    assert result.datasets_reconciled == ["reports"]
    fx.store["record_graph_sync_reconcile"].assert_awaited_once()
    assert fx.store["record_graph_sync_reconcile"].await_args.args[2] == 2


async def test_a_reconcile_skips_unchanged_nodes(harness):
    fx = harness([_event(1, "dataset", "reports")], [_state("reports")])
    report = _report("r1")
    fx.store["list_public_report_graph_metadata"].return_value = [report]
    projection = sync.project_report(report)
    assert projection is not None
    fx.graph["list_synced"].return_value = {"r1": projection.content_hash}
    await sync.run_pass()
    fx.graph["upsert_report"].assert_not_awaited()


async def test_disabling_a_dataset_purges_every_label_it_owns(harness):
    fx = harness([_event(1, "dataset", "spaces")], [_state("spaces", enabled=False)])
    await sync.run_pass()
    assert {c.args for c in fx.graph["purge"].await_args_list} == {
        ("SeizuSpace", "spaces"),
        ("SeizuSubspace", "spaces"),
    }
    assert fx.store["record_graph_sync_reconcile"].await_args.args[2] == 0
    # The instance node goes only once the purge has left nothing hanging from it.
    fx.graph["delete_instance_if_empty"].assert_awaited_once()
    fx.graph["upsert_instance"].assert_not_awaited()


async def test_an_unreachable_graph_ends_the_pass_without_spending_attempts(harness):
    fx = harness([_event(1, "report", "r1"), _event(2, "report", "r2")], [_state("reports")])
    fx.graph["upsert_report"].side_effect = neo4j.exceptions.ServiceUnavailable("down")
    result = await sync.run_pass()
    assert result.aborted and "graph unavailable" in result.aborted
    assert fx.graph["upsert_report"].await_count == 1
    fx.store["fail_graph_sync_events"].assert_not_awaited()
    fx.store["delete_graph_sync_events"].assert_any_await([])


async def test_an_unreachable_graph_at_schema_time_ends_the_pass(harness):
    fx = harness([_event(1, "report", "r1")], [_state("reports")])
    fx.graph["ensure_schema"].side_effect = neo4j.exceptions.ServiceUnavailable("down")
    result = await sync.run_pass()
    assert result.aborted
    fx.graph["upsert_report"].assert_not_awaited()


async def test_a_failing_change_is_retried_then_dropped(harness):
    fx = harness([_event(1, "report", "r1", attempts=0), _event(2, "report", "r2", attempts=2)], [_state("reports")])

    async def upsert(projection):
        raise RuntimeError("bad")

    fx.graph["upsert_report"].side_effect = upsert
    fx.store["get_public_report_graph_metadata"].side_effect = lambda report_id: _report(report_id)
    result = await sync.run_pass()
    fx.store["fail_graph_sync_events"].assert_awaited_once_with([1], "bad")
    fx.store["delete_graph_sync_events"].assert_any_await([2])
    assert (result.events_failed, result.events_dropped) == (1, 1)


async def test_a_due_dataset_is_reconciled_without_events(harness):
    stale = (datetime.now(tz=UTC) - timedelta(days=2)).isoformat()
    fx = harness([], [_state("spaces", reconciled=stale)], GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS=3600)
    result = await sync.run_pass()
    assert result.datasets_reconciled == ["spaces"]
    fx.graph["ensure_schema"].assert_awaited_once()


async def test_nothing_to_do_touches_nothing(harness):
    fx = harness([], [_state("reports")])
    result = await sync.run_pass()
    assert result.events_seen == 0 and result.datasets_reconciled == []
    fx.graph["ensure_schema"].assert_not_awaited()


async def test_space_and_subspace_changes_follow_the_spaces_dataset(harness):
    fx = harness([_event(1, "space", "s1"), _event(2, "subspace", "ss1")], [_state("spaces")])
    await sync.run_pass()
    fx.graph["delete_space"].assert_awaited_once_with("s1")
    fx.graph["delete_subspace"].assert_awaited_once_with("ss1")


async def test_a_dataset_disabled_while_the_batch_is_read_is_purged_not_refreshed(harness):
    """The admin's switch and its outbox row commit together, after the pass started.

    Reading the switches before the batch would see the row with the old
    "enabled" state, reconcile instead of purging, and delete the row.
    """
    fx = harness([_event(1, "dataset", "reports")], [_state("reports", enabled=True)])

    async def batch_then_disable(_limit: int) -> list[GraphSyncEvent]:
        fx.store["list_graph_sync_datasets"].return_value = [_state("reports", enabled=False)]
        return [_event(1, "dataset", "reports")]

    fx.store["list_graph_sync_events"].side_effect = batch_then_disable
    await sync.run_pass()
    fx.graph["purge"].assert_awaited_once_with("SeizuReport", "reports")
    fx.graph["upsert_report"].assert_not_awaited()


async def test_a_reconcile_repairs_edges_even_when_every_node_is_current(harness):
    fx = harness([_event(1, "dataset", "spaces")], [_state("spaces")])
    fx.graph["repair_links"].return_value = 2
    await sync.run_pass()
    fx.graph["repair_links"].assert_awaited_once()
    fx.graph["upsert_space"].assert_not_awaited()
    # The repairs link nodes to the instance, so it must exist first.
    fx.graph["upsert_instance"].assert_awaited_once()
    fx.graph["delete_instance_if_empty"].assert_not_awaited()


async def test_a_purge_does_not_repair_edges(harness):
    fx = harness([_event(1, "dataset", "spaces")], [_state("spaces", enabled=False)])
    await sync.run_pass()
    fx.graph["repair_links"].assert_not_awaited()


async def test_a_reconcile_reads_reports_page_by_page(harness):
    fx = harness([_event(1, "dataset", "reports")], [_state("reports")])
    first = [_report(f"r{n:04d}") for n in range(sync._RECONCILE_PAGE_SIZE)]
    fx.store["list_public_report_graph_metadata"].side_effect = [first, [_report("r9999")]]
    await sync.run_pass()
    calls = [c.args for c in fx.store["list_public_report_graph_metadata"].await_args_list]
    assert calls == [(None, sync._RECONCILE_PAGE_SIZE), ("r0499", sync._RECONCILE_PAGE_SIZE)]
    assert fx.graph["upsert_report"].await_count == sync._RECONCILE_PAGE_SIZE + 1


async def test_a_misconfigured_connection_ends_the_pass_without_spending_attempts(harness):
    from reporting.services.graph_sync.neo4j_client import GraphSyncConfigurationError

    fx = harness([_event(1, "report", "r1")], [_state("reports")])
    fx.graph["ensure_schema"].side_effect = GraphSyncConfigurationError("set GRAPH_SYNC_NEO4J_USER")
    result = await sync.run_pass()
    assert result.aborted and "GRAPH_SYNC_NEO4J_USER" in result.aborted
    fx.store["fail_graph_sync_events"].assert_not_awaited()
    fx.graph["upsert_report"].assert_not_awaited()
