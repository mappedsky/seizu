"""Admin API for graph sync: which datasets are copied into the graph (WF-016).

Mounted only while ``GRAPH_SYNC_ENABLED`` is set. Enabling a dataset exposes it
to everyone who can read the graph, so the request must acknowledge that
explicitly, and the acknowledgement is recorded against the admin who made it.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException

from reporting.authnz import CurrentUser, require_permission
from reporting.authnz.permissions import Permission
from reporting.schema.graph_sync import GraphSyncDatasetInfo, GraphSyncStatus, UpdateGraphSyncDatasetRequest
from reporting.services import graph_sync, report_store
from reporting.services.graph_sync.datasets import all_datasets

logger = logging.getLogger(__name__)
router = APIRouter()


def _dataset_or_404(dataset: str) -> str:
    if dataset not in all_datasets():
        raise HTTPException(status_code=404, detail="Unknown graph sync dataset")
    return dataset


async def _dataset_info(dataset: str) -> GraphSyncDatasetInfo:
    status = await graph_sync.status()
    return next(d for d in status.datasets if d.dataset == dataset)


@router.get("/api/v1/graph-sync", response_model=GraphSyncStatus)
async def get_graph_sync_status(
    current: CurrentUser = Depends(require_permission(Permission.GRAPH_SYNC_READ)),
) -> GraphSyncStatus:
    """Every dataset, what it syncs, whether it is on, and who can read it in the graph."""
    return await graph_sync.status()


@router.put("/api/v1/graph-sync/datasets/{dataset}", response_model=GraphSyncDatasetInfo)
async def update_graph_sync_dataset(
    dataset: str,
    body: UpdateGraphSyncDatasetRequest,
    current: CurrentUser = Depends(require_permission(Permission.GRAPH_SYNC_WRITE)),
) -> GraphSyncDatasetInfo:
    """Enable (backfill) or disable (purge) a dataset.

    Enabling requires ``acknowledge_exposure: true``. Disabling never does:
    removing data from the graph cannot expose anything.
    """
    _dataset_or_404(dataset)
    if body.enabled and not body.acknowledge_exposure:
        raise HTTPException(
            status_code=400,
            detail=(
                "Enabling a dataset makes it readable by every role that can read the graph; "
                "set acknowledge_exposure to true to confirm."
            ),
        )
    await report_store.set_graph_sync_dataset(dataset, body.enabled, current.user.user_id)
    logger.info(
        "graph sync dataset %s",
        "enabled" if body.enabled else "disabled",
        extra={"dataset": dataset, "user_id": current.user.user_id},
    )
    return await _dataset_info(dataset)


@router.post("/api/v1/graph-sync/datasets/{dataset}/reconcile", response_model=GraphSyncDatasetInfo, status_code=202)
async def reconcile_graph_sync_dataset(
    dataset: str,
    current: CurrentUser = Depends(require_permission(Permission.GRAPH_SYNC_WRITE)),
) -> GraphSyncDatasetInfo:
    """Queue a full reconcile of one dataset for the next pass."""
    _dataset_or_404(dataset)
    await report_store.request_graph_sync_reconcile(dataset)
    return await _dataset_info(dataset)
