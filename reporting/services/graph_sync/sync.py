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

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import neo4j.exceptions

from reporting import settings
from reporting.schema.graph_sync import GraphSyncDatasetState, GraphSyncEvent, GraphSyncPassResult
from reporting.services import report_store
from reporting.services.graph_sync import graph
from reporting.services.graph_sync.datasets import DATASETS, REPORTS, SPACES
from reporting.services.graph_sync.neo4j_client import GraphSyncConfigurationError
from reporting.services.graph_sync.projection import (
    NodeProjection,
    project_report,
    project_space,
    project_subspace,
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
_ENTITY_DATASET = {"report": REPORTS.name, "space": SPACES.name, "subspace": SPACES.name}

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


async def _sync_report(report_id: str) -> None:
    projection = project_report(await report_store.get_public_report_graph_metadata(report_id))
    if projection is None:
        await graph.delete_report(report_id)
    else:
        await graph.upsert_report(projection)


async def _sync_space(space_id: str) -> None:
    projection = project_space(await report_store.get_space(space_id))
    if projection is None:
        await graph.delete_space(space_id)
    else:
        await graph.upsert_space(projection)


async def _sync_subspace(subspace_id: str) -> None:
    projection = project_subspace(await report_store.get_subspace(subspace_id))
    if projection is None:
        await graph.delete_subspace(subspace_id)
    else:
        await graph.upsert_subspace(projection)


_ENTITY_SYNC: dict[str, Callable[[str], Awaitable[None]]] = {
    "report": _sync_report,
    "space": _sync_space,
    "subspace": _sync_subspace,
}


# ---------------------------------------------------------------------------
# Whole datasets
# ---------------------------------------------------------------------------


async def _reconcile_label(
    label: str,
    dataset: str,
    desired: list[NodeProjection],
    upsert: Callable[[NodeProjection], Awaitable[None]],
    delete: Callable[[str], Awaitable[None]],
) -> int:
    existing = await graph.list_synced(label, dataset)
    wanted = {p.node_id: p for p in desired}
    for node_id, projection in wanted.items():
        if existing.get(node_id) != projection.content_hash:
            await upsert(projection)
    for node_id in existing.keys() - wanted.keys():
        await delete(node_id)
    return len(wanted)


#: Reports read from the store per query during a reconcile.
_RECONCILE_PAGE_SIZE = 500


async def _reconcile_reports() -> int:
    desired: list[NodeProjection] = []
    after: str | None = None
    while True:
        page = await report_store.list_public_report_graph_metadata(after, _RECONCILE_PAGE_SIZE)
        desired.extend(p for p in (project_report(r) for r in page) if p is not None)
        if len(page) < _RECONCILE_PAGE_SIZE:
            break
        after = page[-1].report_id
    return await _reconcile_label("SeizuReport", REPORTS.name, desired, graph.upsert_report, graph.delete_report)


async def _reconcile_spaces() -> int:
    spaces = [p for p in (project_space(s) for s in await report_store.list_spaces()) if p is not None]
    subspaces = [p for p in (project_subspace(s) for s in await report_store.list_all_subspaces()) if p is not None]
    # Spaces first, so the sub-spaces written next find the space to link to.
    count = await _reconcile_label("SeizuSpace", SPACES.name, spaces, graph.upsert_space, graph.delete_space)
    count += await _reconcile_label(
        "SeizuSubspace", SPACES.name, subspaces, graph.upsert_subspace, graph.delete_subspace
    )
    return count


_DATASET_RECONCILE: dict[str, Callable[[], Awaitable[int]]] = {
    REPORTS.name: _reconcile_reports,
    SPACES.name: _reconcile_spaces,
}


async def reconcile_dataset(dataset: str, enabled: bool) -> int:
    """Make the graph match the store for one dataset; purge it when disabled.

    Nodes are compared by content hash, which says nothing about edges, so an
    enabled reconcile also repairs every membership edge from the node
    properties it derives from. Returns how many nodes the dataset now has.
    """
    definition = DATASETS[dataset]
    try:
        if enabled:
            await graph.upsert_instance()
            count = await _DATASET_RECONCILE[dataset]()
            repaired = await graph.repair_links()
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
            dataset, _now().isoformat(), None, str(exc) or type(exc).__name__
        )
        raise
    await report_store.record_graph_sync_reconcile(dataset, _now().isoformat(), count, None)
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
        if entity_id not in DATASETS:
            logger.warning("graph sync: dropping a reconcile request for unknown dataset %r", entity_id)
            return
        state = states.get(entity_id)
        await reconcile_dataset(entity_id, bool(state and state.enabled))
        return
    dataset = _ENTITY_DATASET.get(entity_type)
    state = states.get(dataset) if dataset else None
    if state is None or not state.enabled:
        return
    await _ENTITY_SYNC[entity_type](entity_id)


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
    if not events and not any(s.dataset in DATASETS and _reconcile_due(s, _now()) for s in states.values()):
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
        if event.entity_type != "dataset" and _ENTITY_DATASET.get(event.entity_type) in reconciling:
            groups.setdefault(("dataset", _ENTITY_DATASET[event.entity_type]), []).append(event)
        else:
            groups.setdefault((event.entity_type, event.entity_id), []).append(event)
    # Dataset reconciles first: they are the switches an admin is waiting on.
    ordered = sorted(groups.items(), key=lambda item: item[0][0] != "dataset")

    applied: list[int] = []
    failed: dict[str, list[GraphSyncEvent]] = {}
    for (entity_type, entity_id), group in ordered:
        try:
            await _apply(entity_type, entity_id, states)
        except GRAPH_UNAVAILABLE as exc:
            result.aborted = f"graph unavailable: {exc}"
            logger.warning("graph sync: Neo4j became unavailable mid-pass; the rest waits", exc_info=True)
            break
        except Exception as exc:
            logger.exception("graph sync: applying %s %s failed", entity_type, entity_id)
            failed.setdefault(str(exc) or type(exc).__name__, []).extend(group)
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
    for name, state in states.items():
        if name not in DATASETS or name in result.datasets_reconciled or not _reconcile_due(state, now):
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
