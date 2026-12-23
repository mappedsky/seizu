"""A graph sync pass: what it writes, deletes, discards, retries and gives up on."""

import asyncio
from contextlib import ExitStack
from dataclasses import replace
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
            "get_scheduled_query": None,
            "get_toolset": None,
            "get_tool": None,
            "get_plugin": None,
            "get_remediation_pull_request": None,
            "list_scheduled_queries": [],
            "list_toolsets": [],
            "list_tools": [],
            "list_plugins": [],
            "list_plugin_skills": [],
            "list_remediation_pull_requests": [],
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
            "upsert",
            "delete",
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
        self.graph["list_synced_by"] = stack.enter_context(
            patch.object(sync.graph, "list_synced_by", AsyncMock(return_value={}))
        )

    def upserted(self, label: str) -> list[str]:
        """Node ids written under ``label``, in order."""
        return [c.args[0].node_id for c in self.graph["upsert"].await_args_list if c.args[0].label == label]

    def deleted(self, label: str) -> list[str]:
        return [c.args[1] for c in self.graph["delete"].await_args_list if c.args[0] == label]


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
    # Last opened, first closed: a test that builds twice patches the same names
    # twice, and unwinding in order would leave the first build's mocks in place.
    for stack in reversed(stacks):
        stack.close()


async def test_a_disabled_feature_does_nothing(harness):
    fx = harness([_event(1, "report", "r1")], [_state("reports")], GRAPH_SYNC_ENABLED=False)
    result = await sync.run_pass()
    assert result.aborted == "graph sync is disabled"
    fx.store["list_graph_sync_events"].assert_not_awaited()


async def test_a_public_report_change_is_written(harness):
    fx = harness([_event(1, "report", "r1"), _event(2, "report", "r1")], [_state("reports")])
    result = await sync.run_pass()
    assert fx.upserted("SeizuReport") == ["r1"]
    # Two rows for one report: one application, both rows removed.
    fx.store["delete_graph_sync_events"].assert_any_await([1, 2])
    assert result.events_applied == 2


async def test_a_report_made_private_is_deleted_not_refreshed(harness):
    fx = harness([_event(1, "report", "r1")], [_state("reports")])
    fx.store["get_public_report_graph_metadata"].return_value = _report(scope="private")
    await sync.run_pass()
    assert fx.deleted("SeizuReport") == ["r1"]
    assert fx.upserted("SeizuReport") == []


async def test_a_deleted_report_is_deleted(harness):
    fx = harness([_event(1, "report", "r1")], [_state("reports")])
    fx.store["get_public_report_graph_metadata"].return_value = None
    await sync.run_pass()
    assert fx.deleted("SeizuReport") == ["r1"]


@pytest.mark.parametrize("states", [[], [_state("reports", enabled=False)]])
async def test_changes_to_a_disabled_dataset_are_discarded(harness, states):
    fx = harness([_event(1, "report", "r1")], states)
    result = await sync.run_pass()
    assert fx.upserted("SeizuReport") == []
    assert fx.deleted("SeizuReport") == []
    fx.store["delete_graph_sync_events"].assert_any_await([1])
    assert result.events_applied == 1


async def test_enabling_a_dataset_backfills_it_and_absorbs_its_entity_changes(harness):
    fx = harness([_event(1, "report", "r9"), _event(2, "dataset", "reports")], [_state("reports")])
    fx.store["list_public_report_graph_metadata"].return_value = [_report("r1"), _report("r2")]
    fx.graph["list_synced"].return_value = {"stale": "x"}
    result = await sync.run_pass()
    assert set(fx.upserted("SeizuReport")) == {"r1", "r2"}
    assert fx.deleted("SeizuReport") == ["stale"]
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
    assert fx.upserted("SeizuReport") == []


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
    fx.graph["upsert"].side_effect = neo4j.exceptions.ServiceUnavailable("down")
    result = await sync.run_pass()
    assert result.aborted and "graph unavailable" in result.aborted
    assert fx.graph["upsert"].await_count == 1
    fx.store["fail_graph_sync_events"].assert_not_awaited()
    fx.store["delete_graph_sync_events"].assert_any_await([])


async def test_an_unreachable_graph_at_schema_time_ends_the_pass(harness):
    fx = harness([_event(1, "report", "r1")], [_state("reports")])
    fx.graph["ensure_schema"].side_effect = neo4j.exceptions.ServiceUnavailable("down")
    result = await sync.run_pass()
    assert result.aborted
    assert fx.upserted("SeizuReport") == []


async def test_a_failing_change_is_retried_then_dropped(harness):
    fx = harness([_event(1, "report", "r1", attempts=0), _event(2, "report", "r2", attempts=2)], [_state("reports")])

    async def upsert(projection):
        raise RuntimeError("bad")

    fx.graph["upsert"].side_effect = upsert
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
    assert fx.deleted("SeizuSpace") == ["s1"]
    assert fx.deleted("SeizuSubspace") == ["ss1"]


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
    assert fx.upserted("SeizuReport") == []


async def test_a_reconcile_repairs_edges_even_when_every_node_is_current(harness):
    fx = harness([_event(1, "dataset", "spaces")], [_state("spaces")])
    fx.graph["repair_links"].return_value = 2
    await sync.run_pass()
    # Only this dataset's edges: another dataset's repairs neither run nor fail it.
    fx.graph["repair_links"].assert_awaited_once_with(("SeizuSpace", "SeizuSubspace"))
    assert fx.upserted("SeizuSpace") == []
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
    assert len(fx.upserted("SeizuReport")) == sync._RECONCILE_PAGE_SIZE + 1


async def test_a_misconfigured_connection_ends_the_pass_without_spending_attempts(harness):
    from reporting.services.graph_sync.neo4j_client import GraphSyncConfigurationError

    fx = harness([_event(1, "report", "r1")], [_state("reports")])
    fx.graph["ensure_schema"].side_effect = GraphSyncConfigurationError("set GRAPH_SYNC_NEO4J_USER")
    result = await sync.run_pass()
    assert result.aborted and "GRAPH_SYNC_NEO4J_USER" in result.aborted
    fx.store["fail_graph_sync_events"].assert_not_awaited()
    assert fx.upserted("SeizuReport") == []


# --- Workflows, toolsets, skills, remediations ------------------------------

from reporting.schema.mcp_config import ToolItem, ToolsetListItem  # noqa: E402
from reporting.schema.plugins import PluginListItem, PluginSkillItem  # noqa: E402
from reporting.schema.remediation import RemediationPullRequest  # noqa: E402
from reporting.schema.report_config import ScheduledQueryItem  # noqa: E402

_T = "2026-01-01T00:00:00+00:00"


def _workflow(workflow_id: str = "w1") -> ScheduledQueryItem:
    return ScheduledQueryItem(
        scheduled_query_id=workflow_id, name="W", cypher="RETURN 1", created_at=_T, updated_at=_T, created_by="u"
    )


def _toolset(toolset_id: str = "ts1") -> ToolsetListItem:
    return ToolsetListItem(toolset_id=toolset_id, name="TS", created_at=_T, updated_at=_T, created_by="u")


def _tool(tool_id: str = "t1", toolset_id: str = "ts1") -> ToolItem:
    return ToolItem(
        tool_id=tool_id,
        toolset_id=toolset_id,
        name="t",
        cypher="RETURN 1",
        created_at=_T,
        updated_at=_T,
        created_by="u",
    )


def _plugin(plugin_id: str = "p1") -> PluginListItem:
    return PluginListItem(plugin_id=plugin_id, name="P", created_at=_T, updated_at=_T, created_by="u")


def _skill(skill_id: str, plugin_id: str = "p1") -> PluginSkillItem:
    return PluginSkillItem(
        plugin_id=plugin_id,
        skill_id=skill_id,
        portable_name=skill_id,
        title=skill_id,
        description="",
        template="t",
        source_path=f"skills/{skill_id}/SKILL.md",
    )


def _remediation(remediation_id: str = "m1") -> RemediationPullRequest:
    return RemediationPullRequest(
        remediation_id=remediation_id,
        github_host="github.com",
        repo="acme/api",
        pr_number=1,
        pr_url="https://github.com/acme/api/pull/1",
        package="werkzeug",
        created_at=_T,
        updated_at=_T,
    )


@pytest.mark.parametrize(
    ("entity_type", "dataset", "getter", "record", "label"),
    [
        ("workflow", "workflows", "get_scheduled_query", _workflow("x1"), "SeizuWorkflow"),
        ("toolset", "toolsets", "get_toolset", _toolset("x1"), "SeizuToolset"),
        ("tool", "toolsets", "get_tool", _tool("x1"), "SeizuTool"),
        ("remediation", "remediations", "get_remediation_pull_request", _remediation("x1"), "SeizuRemediation"),
    ],
)
async def test_each_entity_is_written_under_its_label_or_deleted_when_gone(
    harness, entity_type, dataset, getter, record, label
):
    fx = harness([_event(1, entity_type, "x1")], [_state(dataset)])
    fx.store[getter].return_value = record
    await sync.run_pass()
    assert fx.upserted(label) == ["x1"]

    fx = harness([_event(1, entity_type, "x1")], [_state(dataset)])
    await sync.run_pass()
    assert fx.deleted(label) == ["x1"]


@pytest.mark.parametrize("entity_type", ["workflow", "toolset", "tool", "plugin", "remediation"])
async def test_changes_to_a_disabled_new_dataset_are_discarded(harness, entity_type):
    dataset = sync._ENTITY_DATASET[entity_type]
    fx = harness([_event(1, entity_type, "x1")], [_state(dataset, enabled=False)])
    await sync.run_pass()
    fx.graph["upsert"].assert_not_awaited()
    fx.graph["delete"].assert_not_awaited()


async def test_a_plugin_change_reads_only_its_own_skills_and_rewrites_only_changed_ones(harness):
    fx = harness([_event(1, "plugin", "p1")], [_state("skills")])
    fx.store["get_plugin"].return_value = _plugin("p1")
    fx.store["list_plugin_skills"].return_value = [_skill("same"), _skill("edited"), _skill("new")]
    same = sync.project_skill(_skill("same"))
    assert same is not None
    fx.graph["list_synced_by"].return_value = {"p1/same": same.content_hash, "p1/edited": "old", "p1/removed": "h"}
    await sync.run_pass()
    fx.graph["list_synced_by"].assert_awaited_once_with("SeizuSkill", "skills", "plugin_id", "p1")
    fx.graph["list_synced"].assert_not_awaited()
    assert fx.upserted("SeizuPlugin") == ["p1"]
    assert fx.upserted("SeizuSkill") == ["p1/edited", "p1/new"]
    assert fx.deleted("SeizuSkill") == ["p1/removed"]


async def test_a_deleted_plugin_takes_its_skills_with_it(harness):
    fx = harness([_event(1, "plugin", "p1")], [_state("skills")])
    fx.graph["list_synced_by"].return_value = {"p1/a": "h"}
    await sync.run_pass()
    assert fx.deleted("SeizuPlugin") == ["p1"]
    assert fx.deleted("SeizuSkill") == ["p1/a"]
    fx.store["list_plugin_skills"].assert_not_awaited()


@pytest.mark.parametrize(
    ("dataset", "stubs", "order"),
    [
        (
            "toolsets",
            {"list_toolsets": [_toolset("ts1")], "list_tools": [_tool("t1", "ts1")]},
            ["SeizuToolset", "SeizuTool"],
        ),
        (
            "skills",
            {"list_plugins": [_plugin("p1")], "list_plugin_skills": [_skill("s1")]},
            ["SeizuPlugin", "SeizuSkill"],
        ),
        ("workflows", {"list_scheduled_queries": [_workflow("w1")]}, ["SeizuWorkflow"]),
        ("remediations", {"list_remediation_pull_requests": [_remediation("m1")]}, ["SeizuRemediation"]),
    ],
)
async def test_a_dataset_reconcile_writes_parents_before_children(harness, dataset, stubs, order):
    fx = harness([_event(1, "dataset", dataset)], [_state(dataset)])
    for name, value in stubs.items():
        fx.store[name].return_value = value
    await sync.run_pass()
    assert [c.args[0].label for c in fx.graph["upsert"].await_args_list] == order
    assert fx.store["record_graph_sync_reconcile"].await_args.args[2] == len(order)


async def test_every_remediation_is_reconciled_whatever_its_state(harness):
    fx = harness([_event(1, "dataset", "remediations")], [_state("remediations")])
    await sync.run_pass()
    fx.store["list_remediation_pull_requests"].assert_awaited_once_with(limit=None)


# --- Workflow plugins' datasets ---------------------------------------------


@pytest.fixture
def targets(mocker):
    """The records of an installed plugin's dataset, by key."""
    from reporting.temporal_workflows import plugin_loader
    from reporting.workflow_plugins import API_VERSION, GraphSyncDataset, WorkflowPlugin

    records: dict[str, dict[str, Any]] = {}

    async def read(keys):
        return [r for key, r in records.items() if keys is None or key in keys]

    dataset = GraphSyncDataset(
        name="targets",
        title="Targets",
        description="Targets.",
        label="SeizuExampleTarget",
        key="target",
        properties=("target",),
        synced=("Targets",),
        never_synced=(),
        read=read,
    )
    plugin = WorkflowPlugin(name="example", api_version=API_VERSION, workflows=[], graph_sync_datasets=[dataset])
    mocker.patch.object(plugin_loader, "workflow_plugins", return_value=(plugin,))
    return records


async def test_a_plugin_record_is_written_or_deleted_when_gone(harness, targets):
    targets["a"] = {"target": "a"}
    fx = harness(
        [_event(1, "example__targets", "a"), _event(2, "example__targets", "gone")], [_state("example__targets")]
    )
    result = await sync.run_pass()
    assert result.events_applied == 2
    assert fx.upserted("SeizuExampleTarget") == ["a"]
    assert fx.deleted("SeizuExampleTarget") == ["gone"]


async def test_a_plugin_dataset_is_reconciled_and_absorbs_its_changes(harness, targets):
    targets.update(a={"target": "a"}, b={"target": "b"})
    fx = harness(
        [_event(1, "dataset", "example__targets"), _event(2, "example__targets", "a")], [_state("example__targets")]
    )
    fx.graph["list_synced"].return_value = {"old": "h"}
    result = await sync.run_pass()
    assert result.events_applied == 2
    assert fx.upserted("SeizuExampleTarget") == ["a", "b"]
    assert fx.deleted("SeizuExampleTarget") == ["old"]
    fx.graph["repair_links"].assert_awaited_once_with(("SeizuExampleTarget",))
    assert fx.store["record_graph_sync_reconcile"].await_args.args[2] == 2


async def test_a_disabled_plugin_dataset_is_purged_and_its_changes_discarded(harness, targets):
    targets["a"] = {"target": "a"}
    fx = harness([_event(1, "dataset", "example__targets")], [_state("example__targets", enabled=False)])
    await sync.run_pass()
    fx.graph["purge"].assert_awaited_once_with("SeizuExampleTarget", "example__targets")
    fx = harness([_event(1, "example__targets", "a")], [_state("example__targets", enabled=False)])
    await sync.run_pass()
    fx.graph["upsert"].assert_not_awaited()


async def test_a_removed_plugins_changes_are_dropped_and_its_dataset_left_alone(harness):
    state = _state("example__targets", reconciled=_NOW)
    fx = harness([_event(1, "example__targets", "a"), _event(2, "dataset", "example__targets")], [state])
    result = await sync.run_pass()
    assert (result.events_applied, result.events_failed, result.aborted) == (2, 0, None)
    for name in ("upsert", "delete", "purge"):
        fx.graph[name].assert_not_awaited()


async def test_a_plugin_that_does_not_answer_holds_up_only_its_own_changes(harness, targets, mocker):
    calls = 0

    async def read(keys):
        nonlocal calls
        calls += 1
        await asyncio.sleep(60)

    (dataset,) = sync.plugin_datasets().values()
    mocker.patch.object(sync, "plugin_datasets", return_value={"example__targets": replace(dataset, read=read)})
    mocker.patch.object(sync, "_PLUGIN_READ_SECONDS", 0.01)
    changes = [_event(i, "example__targets", str(i)) for i in range(1, 4)]
    fx = harness([*changes, _event(9, "report", "r1")], [_state("reports"), _state("example__targets")])
    result = await sync.run_pass()
    assert (calls, result.events_applied, result.events_failed, result.aborted) == (1, 1, 3, None)
    assert fx.upserted("SeizuReport") == ["r1"]
    # Nor does it keep a purge of another dataset from running.
    fx = harness(
        [_event(1, "dataset", "example__targets"), _event(2, "dataset", "reports")],
        [_state("reports", enabled=False), _state("example__targets")],
    )
    await sync.run_pass()
    fx.graph["purge"].assert_awaited_once_with("SeizuReport", "reports")
