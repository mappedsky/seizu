"""Search Seizu's own records, applying the caller's access to each one.

Search runs over PostgreSQL rather than the graph so the per-record access rules
apply to every query (STO-018).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from reporting.authnz import CurrentUser, get_current_user, require_permission
from reporting.authnz.permissions import Permission
from reporting.schema.search import (
    ReportSearchRequest,
    ReportSearchResponse,
    SearchError,
    SearchRequest,
    SearchResponse,
    SuggestRequest,
    SuggestResponse,
)
from reporting.services import report_store
from reporting.services import search as search_service

router = APIRouter()


@router.get("/api/v1/search/reports", response_model=ReportSearchResponse)
async def search_reports(
    request: Annotated[ReportSearchRequest, Query()],
    current: CurrentUser = Depends(require_permission(Permission.REPORTS_READ)),
) -> ReportSearchResponse:
    """Full-text search over the current version of every report the caller can see.

    Covers names, row headings, captions, markdown and queries. Drafts are found
    only by their owner, as when listing reports. Seizu redacts the terms from
    its own access log and traces; a proxy in front of it may still log them, so
    prefer ``POST``.
    """
    return await _search(request, current)


@router.post("/api/v1/search/reports", response_model=ReportSearchResponse)
async def search_reports_post(
    request: ReportSearchRequest,
    current: CurrentUser = Depends(require_permission(Permission.REPORTS_READ)),
) -> ReportSearchResponse:
    """The same search with the terms in the body, so no URL anywhere carries them.

    Reads nothing it does not return, so it is safe to repeat.
    """
    return await _search(request, current)


async def _search(request: ReportSearchRequest, current: CurrentUser) -> ReportSearchResponse:
    try:
        results = await report_store.search_reports(request.query, current.user.user_id, limit=request.limit)
    except SearchError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return ReportSearchResponse(query=request.query, results=results)


@router.post("/api/v1/search", response_model=SearchResponse)
async def search_all(
    request: SearchRequest,
    current: CurrentUser = Depends(get_current_user),
) -> SearchResponse:
    """Full-text search across reports, spaces, workflows, toolsets, plugins and scheduled chats.

    Each section is searched only if the caller holds the permission its own
    list route requires, and `sections` names those searched. Reports are
    searched as by `/api/v1/search/reports`; other records by name and
    description. Scheduled chats are found only by their owner.
    """
    try:
        return await search_service.search(request.query, current, request.limit)
    except SearchError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


@router.post("/api/v1/search/suggest", response_model=SuggestResponse)
async def suggest(
    request: SuggestRequest,
    current: CurrentUser = Depends(get_current_user),
) -> SuggestResponse:
    """Records the caller can read whose names contain every word typed so far, for autocomplete.

    A name starting with the text comes first, then one with a word starting
    with it, then any other. Text with no run of three letters or digits
    suggests nothing: it would match too much to be worth the query.
    """
    try:
        return await search_service.suggest(request.query, current, request.limit)
    except SearchError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
