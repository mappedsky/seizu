from typing import Any

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse

from reporting.authnz import CurrentUser, require_permission
from reporting.authnz.permissions import Permission
from reporting.schema.ids import STORE_ID_MAX_LENGTH, STORE_ID_PATTERN
from reporting.schema.report_config import (
    QueryHistoryItem,
    QueryHistoryListResponse,
    QueryHistoryThread,
    QueryHistoryThreadListResponse,
    RenameQueryHistoryThreadRequest,
)
from reporting.services import report_store

router = APIRouter()


@router.get("/api/v1/query-history", response_model=QueryHistoryListResponse)
async def list_query_history(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    thread_id: str | None = Query(default=None, max_length=STORE_ID_MAX_LENGTH, pattern=STORE_ID_PATTERN),
    before: str | None = Query(default=None, max_length=STORE_ID_MAX_LENGTH, pattern=STORE_ID_PATTERN),
    current: CurrentUser = Depends(require_permission(Permission.QUERY_HISTORY_READ)),
) -> Any:
    """Return the authenticated user's query history, paginated newest-first.

    History is strictly scoped to the calling user — other users' history is
    never returned. ``thread_id`` narrows it to the runs of one console query.
    ``before`` narrows it to entries older than that history id, and ``total`` to
    how many there are: page by it to be unaffected by runs added meanwhile.
    """
    items, total = await report_store.list_query_history(
        user_id=current.user.user_id,
        page=page,
        per_page=per_page,
        thread_id=thread_id,
        before=before,
    )
    return QueryHistoryListResponse(
        items=items,
        total=total,
        page=page,
        per_page=per_page,
    )


@router.get("/api/v1/query-history/{history_id}", response_model=QueryHistoryItem)
async def get_query_history_item(
    history_id: str,
    current: CurrentUser = Depends(require_permission(Permission.QUERY_HISTORY_READ)),
) -> Any:
    """Return a single query history item by ID, scoped to the current user."""
    item = await report_store.get_query_history_item(
        user_id=current.user.user_id,
        history_id=history_id,
    )
    if item is None:
        return JSONResponse(content={"error": "Not found"}, status_code=404)
    return item


@router.get("/api/v1/query-threads", response_model=QueryHistoryThreadListResponse)
async def list_query_history_threads(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    current: CurrentUser = Depends(require_permission(Permission.QUERY_EXECUTE, Permission.QUERY_HISTORY_READ)),
) -> Any:
    """Return the caller's console queries, most recently run first.

    Each groups the runs recorded under it, which
    ``GET /api/v1/query-history?thread_id=`` lists.
    """
    items, total = await report_store.list_query_history_threads(
        user_id=current.user.user_id,
        page=page,
        per_page=per_page,
    )
    return QueryHistoryThreadListResponse(items=items, total=total, page=page, per_page=per_page)


@router.patch("/api/v1/query-threads/{thread_id}", response_model=QueryHistoryThread)
async def rename_query_history_thread(
    body: RenameQueryHistoryThreadRequest,
    thread_id: str = Path(max_length=STORE_ID_MAX_LENGTH, pattern=STORE_ID_PATTERN),
    current: CurrentUser = Depends(require_permission(Permission.QUERY_EXECUTE, Permission.QUERY_HISTORY_READ)),
) -> Any:
    """Rename one of the caller's console queries."""
    thread = await report_store.rename_query_history_thread(
        user_id=current.user.user_id,
        thread_id=thread_id,
        title=body.title,
    )
    if thread is None:
        return JSONResponse(content={"error": "Not found"}, status_code=404)
    return thread
