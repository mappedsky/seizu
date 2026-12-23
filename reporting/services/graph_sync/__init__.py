"""Graph sync: copy selected Seizu records into the graph, for search and joins.

Writers record changes in an outbox inside their own transaction
(``report_store``); a Temporal Schedule drains it (:mod:`.sync`); admins choose
the datasets (:mod:`.datasets`) from the Graph Sync page. See WF-015 to WF-017.
"""

from reporting import settings
from reporting.authnz.permissions import BUILTIN_ROLES, Permission, expand_permission_aliases
from reporting.schema.graph_sync import GraphSyncDatasetInfo, GraphSyncDatasetState, GraphSyncStatus
from reporting.services import report_store
from reporting.services.graph_sync.datasets import DatasetDef, all_datasets

#: Holding any of these lets a user read whatever graph sync writes: directly,
#: or by authoring Cypher (a report panel, a tool, a workflow) that others run.
GRAPH_READ_PERMISSIONS: frozenset[str] = frozenset(
    {
        Permission.QUERY_EXECUTE.value,
        Permission.REPORTS_WRITE.value,
        Permission.TOOLS_WRITE.value,
        Permission.WORKFLOWS_WRITE.value,
    }
)

__all__ = ["DatasetDef", "GRAPH_READ_PERMISSIONS", "all_datasets", "graph_readers", "status"]


async def graph_readers() -> list[str]:
    """Names of the roles whose holders can read synced nodes, built-in first."""
    if not settings.DEVELOPMENT_ONLY_REQUIRE_AUTH:
        # Every request gets every permission.
        return ["everyone (authentication is disabled)"]
    names = [
        name
        for name, permissions in BUILTIN_ROLES.items()
        if expand_permission_aliases(frozenset(p.value for p in permissions)) & GRAPH_READ_PERMISSIONS
    ]
    for role in await report_store.list_roles():
        if expand_permission_aliases(frozenset(role.permissions)) & GRAPH_READ_PERMISSIONS:
            names.append(role.name)
    return names


def _purge_pending(state: GraphSyncDatasetState | None) -> bool:
    """Disabled after being enabled, and no purge has yet confirmed the graph empty.

    A failed purge leaves the last count in place, so this stays true until one succeeds.
    """
    if state is None or state.enabled or state.acknowledged_at is None:
        return False
    return state.node_count != 0


async def status() -> GraphSyncStatus:
    states = {s.dataset: s for s in await report_store.list_graph_sync_datasets()}
    datasets = []
    for name, definition in all_datasets().items():
        state = states.get(name)
        datasets.append(
            GraphSyncDatasetInfo(
                **(state.model_dump() if state else {"dataset": name}),
                title=definition.title,
                description=definition.description,
                read_permission=definition.read_permission.value,
                labels=list(definition.labels),
                synced=list(definition.synced),
                never_synced=list(definition.never_synced),
                purge_pending=_purge_pending(state),
            )
        )
    return GraphSyncStatus(
        pending_events=await report_store.count_graph_sync_events(),
        reconcile_interval_seconds=settings.GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS,
        graph_readers=await graph_readers(),
        datasets=datasets,
    )
