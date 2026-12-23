"""Graph sync passes: drain the outbox, then reconcile whatever is due.

An outbox row says only that an entity changed. Applying it re-reads the
entity's current state and either writes what the projection allows or deletes
what is in the graph, so rows can be applied in any order, any number of times,
and a report made private is removed rather than refreshed.

Each batch is decided against the dataset switches read *after* the batch. A
switch and its outbox row commit together, so every row in the batch has its
switch visible to that read; a switch flipped later queues a row this pass has
not taken, and the next pass applies it. A change to a disabled dataset is
discarded, because disabling queued a purge of the whole dataset already.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import neo4j.exceptions

from reporting import settings
from reporting.schema.graph_sync import GraphSyncDatasetState, GraphSyncEvent, GraphSyncPassResult
from reporting.services import report_store
from reporting.services.graph_sync import graph
from reporting.services.graph_sync.datasets import (
    REMEDIATIONS,
    REPORTS,
    SKILLS,
    SPACES,
    TOOLSETS,
    WORKFLOWS,
    all_datasets,
    plugin_datasets,
)
from reporting.services.graph_sync.neo4j_client import GraphSyncConfigurationError
from reporting.services.graph_sync.projection import (
    NodeProjection,
    project_plugin,
    project_plugin_record,
    project_remediation,
    project_report,
    project_skill,
    project_space,
    project_subspace,
    project_tool,
    project_toolset,
    project_workflow,
)

logger = logging.getLogger(__name__)

#: Failures that mean "the graph is not reachable", not "this change is bad":
#: down, refusing the credentials, or not to be sent them. They end the pass
#: without counting an attempt against anything.
GRAPH_UNAVAILABLE: tuple[type[BaseException], ...] = (
    neo4j.exceptions.ServiceUnavailable,
    neo4j.exceptions.SessionExpired,
    neo4j.exceptions.AuthError,
    GraphSyncConfigurationError,
)

#: Which dataset an entity's changes belong to.
_ENTITY_DATASET = {
    "report": REPORTS.name,
    "space": SPACES.name,
    "subspace": SPACES.name,
    "workflow": WORKFLOWS.name,
    "toolset": TOOLSETS.name,
    "tool": TOOLSETS.name,
    "plugin": SKILLS.name,
    "remediation": REMEDIATIONS.name,
}


def _dataset_of(entity_type: str) -> str | None:
    """The dataset a change belongs to. A workflow plugin's changes name theirs directly."""
    return _ENTITY_DATASET.get(entity_type) or (entity_type if entity_type in plugin_datasets() else None)


#: When this process last made sure the constraints and indexes exist. Checked
#: again every reconcile interval, so a graph that was wiped gets them back.
_schema_checked_at: datetime | None = None


def _now() -> datetime:
    return datetime.now(tz=UTC)


async def _ensure_schema() -> None:
    global _schema_checked_at
    now = _now()
    interval = timedelta(seconds=max(0, settings.GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS))
    if _schema_checked_at is None or now - _schema_checked_at >= interval:
        await graph.ensure_schema()
        _schema_checked_at = now


# ---------------------------------------------------------------------------
# One entity
# ---------------------------------------------------------------------------


async def _write(label: str, node_id: str, projection: NodeProjection | None) -> None:
    """Write what the projection allows, or delete the node when it allows nothing."""
    if projection is None:
        await graph.delete(label, node_id)
    else:
        await graph.upsert(projection)


async def _sync_report(report_id: str) -> None:
    await _write(
        "SeizuReport", report_id, project_report(await report_store.get_public_report_graph_metadata(report_id))
    )


async def _sync_space(space_id: str) -> None:
    await _write("SeizuSpace", space_id, project_space(await report_store.get_space(space_id)))


async def _sync_subspace(subspace_id: str) -> None:
    await _write("SeizuSubspace", subspace_id, project_subspace(await report_store.get_subspace(subspace_id)))


async def _sync_workflow(workflow_id: str) -> None:
    await _write("SeizuWorkflow", workflow_id, project_workflow(await report_store.get_scheduled_query(workflow_id)))


async def _sync_toolset(toolset_id: str) -> None:
    await _write("SeizuToolset", toolset_id, project_toolset(await report_store.get_toolset(toolset_id)))


async def _sync_tool(tool_id: str) -> None:
    await _write("SeizuTool", tool_id, project_tool(await report_store.get_tool(tool_id)))


async def _sync_plugin(plugin_id: str) -> None:
    """A plugin and its skills: skills have no outbox rows of their own."""
    plugin = await report_store.get_plugin(plugin_id)
    skills = [] if plugin is None else await report_store.list_plugin_skills(plugin_id)
    wanted = {p.node_id: p for p in (project_skill(s) for s in skills) if p is not None}
    await _write("SeizuPlugin", plugin_id, project_plugin(plugin))
    existing = await graph.list_synced_by("SeizuSkill", SKILLS.name, "plugin_id", plugin_id)
    for node_id, projection in wanted.items():
        if existing.get(node_id) != projection.content_hash:
            await graph.upsert(projection)
    for node_id in existing:
        if node_id not in wanted:
            await graph.delete("SeizuSkill", node_id)


async def _sync_remediation(remediation_id: str) -> None:
    pull_request = await report_store.get_remediation_pull_request(remediation_id)
    await _write("SeizuRemediation", remediation_id, project_remediation(pull_request))


#: How long a workflow plugin may take to read its records, once. All datasets share a pass.
_PLUGIN_READ_SECONDS = 120.0


class PluginReadTimeout(Exception):
    """A workflow plugin did not return its records in time."""


async def _read_plugin_records(dataset: str, keys: Sequence[str] | None) -> Sequence[Mapping[str, Any]]:
    try:
        async with asyncio.timeout(_PLUGIN_READ_SECONDS) as limit:
            return await plugin_datasets()[dataset].read(keys)
    except TimeoutError as exc:
        if not limit.expired():
            raise
        raise PluginReadTimeout(
            f"The workflow plugin did not return its records within {_PLUGIN_READ_SECONDS:g} seconds"
        ) from exc


async def _sync_plugin_record(dataset: str, key: str) -> None:
    definition = plugin_datasets()[dataset]
    records = [r for r in await _read_plugin_records(dataset, [key]) if r.get(definition.key) == key]
    projection = project_plugin_record(dataset, definition, records[0]) if records else None
    await _write(definition.label, key, projection)


_ENTITY_SYNC: dict[str, Callable[[str], Awaitable[None]]] = {
    "report": _sync_report,
    "space": _sync_space,
    "subspace": _sync_subspace,
    "workflow": _sync_workflow,
    "toolset": _sync_toolset,
    "tool": _sync_tool,
    "plugin": _sync_plugin,
    "remediation": _sync_remediation,
}


# ---------------------------------------------------------------------------
# Whole datasets
# ---------------------------------------------------------------------------


async def _reconcile_label(label: str, dataset: str, desired: list[NodeProjection]) -> int:
    existing = await graph.list_synced(label, dataset)
    wanted = {p.node_id: p for p in desired}
    for node_id, projection in wanted.items():
        if existing.get(node_id) != projection.content_hash:
            await graph.upsert(projection)
    for node_id in existing.keys() - wanted.keys():
        await graph.delete(label, node_id)
    return len(wanted)


def _present(projections: Iterable[NodeProjection | None]) -> list[NodeProjection]:
    return [p for p in projections if p is not None]


#: Reports read from the store per query during a reconcile.
_RECONCILE_PAGE_SIZE = 500


async def _reconcile_reports() -> int:
    desired: list[NodeProjection] = []
    after: str | None = None
    while True:
        page = await report_store.list_public_report_graph_metadata(after, _RECONCILE_PAGE_SIZE)
        desired.extend(_present(project_report(r) for r in page))
        if len(page) < _RECONCILE_PAGE_SIZE:
            break
        after = page[-1].report_id
    return await _reconcile_label("SeizuReport", REPORTS.name, desired)


async def _reconcile_spaces() -> int:
    spaces = _present(project_space(s) for s in await report_store.list_spaces())
    subspaces = _present(project_subspace(s) for s in await report_store.list_all_subspaces())
    # Parents first, so the children written next find the node to link to.
    count = await _reconcile_label("SeizuSpace", SPACES.name, spaces)
    return count + await _reconcile_label("SeizuSubspace", SPACES.name, subspaces)


async def _reconcile_workflows() -> int:
    workflows = _present(project_workflow(w) for w in await report_store.list_scheduled_queries())
    return await _reconcile_label("SeizuWorkflow", WORKFLOWS.name, workflows)


async def _reconcile_toolsets() -> int:
    toolsets = await report_store.list_toolsets()
    tools = [tool for toolset in toolsets for tool in await report_store.list_tools(toolset.toolset_id)]
    count = await _reconcile_label("SeizuToolset", TOOLSETS.name, _present(project_toolset(t) for t in toolsets))
    return count + await _reconcile_label("SeizuTool", TOOLSETS.name, _present(project_tool(t) for t in tools))


async def _reconcile_skills() -> int:
    plugins = await report_store.list_plugins()
    skills = [skill for plugin in plugins for skill in await report_store.list_plugin_skills(plugin.plugin_id)]
    count = await _reconcile_label("SeizuPlugin", SKILLS.name, _present(project_plugin(p) for p in plugins))
    return count + await _reconcile_label("SeizuSkill", SKILLS.name, _present(project_skill(s) for s in skills))


async def _reconcile_remediations() -> int:
    pull_requests = await report_store.list_remediation_pull_requests(limit=None)
    remediations = _present(project_remediation(pr) for pr in pull_requests)
    return await _reconcile_label("SeizuRemediation", REMEDIATIONS.name, remediations)


async def _reconcile_plugin_dataset(dataset: str) -> int:
    definition = plugin_datasets()[dataset]
    records = await _read_plugin_records(dataset, None)
    projections = [project_plugin_record(dataset, definition, record) for record in records]
    return await _reconcile_label(definition.label, dataset, projections)


_DATASET_RECONCILE: dict[str, Callable[[], Awaitable[int]]] = {
    REPORTS.name: _reconcile_reports,
    SPACES.name: _reconcile_spaces,
    WORKFLOWS.name: _reconcile_workflows,
    TOOLSETS.name: _reconcile_toolsets,
    SKILLS.name: _reconcile_skills,
    REMEDIATIONS.name: _reconcile_remediations,
}


async def reconcile_dataset(dataset: str, enabled: bool) -> int:
    """Make the graph match the store for one dataset; purge it when disabled.

    Nodes are compared by content hash, which says nothing about edges, so an
    enabled reconcile also repairs the edges from this dataset's nodes, from
    the node properties they derive from. Returns how many nodes the dataset
    now has.
    """
    definition = all_datasets()[dataset]
    try:
        if enabled:
            await graph.upsert_instance()
            reconcile = _DATASET_RECONCILE.get(dataset)
            count = await (reconcile() if reconcile else _reconcile_plugin_dataset(dataset))
            repaired = await graph.repair_links(definition.labels)
            if repaired:
                logger.warning("graph sync: repaired %d membership edge(s) while reconciling %s", repaired, dataset)
        else:
            count = 0
            for label in definition.labels:
                await graph.purge(label, dataset)
            await graph.delete_instance_if_empty()
    except GRAPH_UNAVAILABLE:
        raise
    except Exception as exc:
        await report_store.record_graph_sync_reconcile(
            dataset, _now().isoformat(), None, str(exc) or type(exc).__name__, enabled=enabled
        )
        raise
    await report_store.record_graph_sync_reconcile(dataset, _now().isoformat(), count, None, enabled=enabled)
    return count


def _reconcile_due(state: GraphSyncDatasetState, now: datetime) -> bool:
    if state.last_reconciled_at is None:
        return True
    try:
        last = datetime.fromisoformat(state.last_reconciled_at)
    except ValueError:
        return True
    return now - last >= timedelta(seconds=max(0, settings.GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS))


# ---------------------------------------------------------------------------
# A pass
# ---------------------------------------------------------------------------


async def _apply(entity_type: str, entity_id: str, states: dict[str, GraphSyncDatasetState]) -> None:
    if entity_type == "dataset":
        if entity_id not in all_datasets():
            logger.warning("graph sync: dropping a reconcile request for unknown dataset %r", entity_id)
            return
        state = states.get(entity_id)
        await reconcile_dataset(entity_id, bool(state and state.enabled))
        return
    dataset = _dataset_of(entity_type)
    if dataset is None:
        logger.warning("graph sync: dropping a change to a record of unknown type %r", entity_type)
        return
    state = states.get(dataset)
    if state is None or not state.enabled:
        return
    if entity_type in _ENTITY_SYNC:
        await _ENTITY_SYNC[entity_type](entity_id)
    else:
        await _sync_plugin_record(dataset, entity_id)


async def run_pass() -> GraphSyncPassResult:
    """Drain one batch of the outbox, then reconcile every dataset that is due."""
    result = GraphSyncPassResult()
    if not settings.GRAPH_SYNC_ENABLED:
        result.aborted = "graph sync is disabled"
        return result

    # The batch before the switches: see the module docstring.
    events = await report_store.list_graph_sync_events(max(1, settings.GRAPH_SYNC_BATCH_SIZE))
    states = {s.dataset: s for s in await report_store.list_graph_sync_datasets()}
    result.events_seen = len(events)
    datasets = all_datasets()
    if not events and not any(s.dataset in datasets and _reconcile_due(s, _now()) for s in states.values()):
        return result

    try:
        await _ensure_schema()
    except GRAPH_UNAVAILABLE as exc:
        result.aborted = f"graph unavailable: {exc}"
        logger.warning("graph sync: Neo4j unavailable, skipping this pass", exc_info=True)
        return result

    # A dataset-wide reconcile in this batch makes the batch's entity changes for
    # that dataset redundant: it reads the same current state for all of them.
    reconciling = {e.entity_id for e in events if e.entity_type == "dataset"}
    # Several rows for one entity collapse into one application.
    groups: dict[tuple[str, str], list[GraphSyncEvent]] = {}
    for event in events:
        dataset = None if event.entity_type == "dataset" else _dataset_of(event.entity_type)
        if dataset in reconciling:
            groups.setdefault(("dataset", dataset), []).append(event)
        else:
            groups.setdefault((event.entity_type, event.entity_id), []).append(event)
    # Dataset reconciles first: they are the switches an admin is waiting on.
    ordered = sorted(groups.items(), key=lambda item: item[0][0] != "dataset")

    applied: list[int] = []
    failed: dict[str, list[GraphSyncEvent]] = {}
    # Datasets whose plugin did not answer: the rest of their changes would each wait as long.
    timed_out: dict[str, str] = {}
    for (entity_type, entity_id), group in ordered:
        if entity_type in timed_out:
            failed[timed_out[entity_type]].extend(group)
            continue
        try:
            await _apply(entity_type, entity_id, states)
        except GRAPH_UNAVAILABLE as exc:
            result.aborted = f"graph unavailable: {exc}"
            logger.warning("graph sync: Neo4j became unavailable mid-pass; the rest waits", exc_info=True)
            break
        except Exception as exc:
            logger.exception("graph sync: applying %s %s failed", entity_type, entity_id)
            failed.setdefault(str(exc) or type(exc).__name__, []).extend(group)
            if entity_type != "dataset" and isinstance(exc, PluginReadTimeout):
                timed_out[entity_type] = str(exc)
        else:
            applied.extend(e.event_id for e in group)
            if entity_type == "dataset":
                result.datasets_reconciled.append(entity_id)

    await report_store.delete_graph_sync_events(applied)
    result.events_applied = len(applied)
    for error, group in failed.items():
        exhausted = [e.event_id for e in group if e.attempts + 1 >= max(1, settings.GRAPH_SYNC_MAX_ATTEMPTS)]
        retry = [e.event_id for e in group if e.event_id not in exhausted]
        if exhausted:
            logger.error(
                "graph sync: giving up on %d change(s) after %d attempts; the next reconcile repairs them: %s",
                len(exhausted),
                settings.GRAPH_SYNC_MAX_ATTEMPTS,
                error,
            )
            await report_store.delete_graph_sync_events(exhausted)
        await report_store.fail_graph_sync_events(retry, error)
        result.events_failed += len(retry)
        result.events_dropped += len(exhausted)

    if result.aborted is None:
        await _reconcile_due_datasets(states, result)
    return result


async def _reconcile_due_datasets(states: dict[str, GraphSyncDatasetState], result: GraphSyncPassResult) -> None:
    now = _now()
    datasets = all_datasets()
    for name, state in states.items():
        if name not in datasets or name in result.datasets_reconciled or not _reconcile_due(state, now):
            continue
        try:
            await reconcile_dataset(name, state.enabled)
        except GRAPH_UNAVAILABLE as exc:
            result.aborted = f"graph unavailable: {exc}"
            return
        except Exception:
            # Recorded on the dataset by reconcile_dataset; the next pass retries.
            logger.exception("graph sync: reconciling dataset %s failed", name)
            continue
        result.datasets_reconciled.append(name)
