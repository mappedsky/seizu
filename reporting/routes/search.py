"""Search Seizu's own records, applying the caller's access to each one.

Search runs over PostgreSQL rather than the graph so the per-record access rules
apply to every query (STO-018).
"""

from fastapi import APIRouter, Depends, Query

from reporting.authnz import CurrentUser, require_permission
from reporting.authnz.permissions import Permission
from reporting.schema.search import ReportSearchResponse
from reporting.services import report_store

router = APIRouter()


@router.get("/api/v1/search/reports", response_model=ReportSearchResponse)
async def search_reports(
    q: str = Query(min_length=1, max_length=500, description="Words to find; quotes, OR and -word are supported."),
    limit: int = Query(default=10, ge=1, le=50, description="Most reports to return."),
    current: CurrentUser = Depends(require_permission(Permission.REPORTS_READ)),
) -> ReportSearchResponse:
    """Full-text search over the current version of every report the caller can see.

    Covers names, row headings, captions, markdown and queries. Drafts are found
    only by their owner, as when listing reports.
    """
    results = await report_store.search_reports(q, current.user.user_id, limit=limit)
    return ReportSearchResponse(query=q, results=results)
