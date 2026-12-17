"""The report search API searches as the caller."""

from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient

from reporting.app import create_app
from reporting.authnz import CurrentUser, get_current_user
from reporting.authnz.permissions import Permission
from reporting.schema.report_config import ReportListItem, User
from reporting.schema.search import ReportSearchMatch, ReportSearchResult

_NOW = "2026-01-01T00:00:00+00:00"


def _client(permissions: frozenset[str]) -> AsyncClient:
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user=User(user_id="alice", sub="s", iss="i", created_at=_NOW, last_login=_NOW),
        jwt_claims={},
        permissions=permissions,
    )
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _hit() -> ReportSearchResult:
    return ReportSearchResult(
        report=ReportListItem(
            report_id="r1",
            name="Exposure",
            current_version=2,
            created_at=_NOW,
            updated_at=_NOW,
            created_by="alice",
            updated_by="alice",
            access={"scope": "private"},
        ),
        score=1.0,
        matches=[ReportSearchMatch(kind="markdown", heading="Ingress", snippet="load balancers")],
    )


async def test_search_passes_the_caller_so_their_access_applies(mocker):
    search = mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[_hit()]))
    async with _client(frozenset({Permission.REPORTS_READ.value})) as client:
        response = await client.get("/api/v1/search/reports", params={"q": "load balancers", "limit": 5})
    assert response.status_code == 200
    search.assert_awaited_once_with("load balancers", "alice", limit=5)
    body = response.json()
    assert body["query"] == "load balancers"
    assert body["results"][0]["report"]["report_id"] == "r1"
    assert body["results"][0]["matches"][0]["snippet"] == "load balancers"


async def test_search_requires_reports_read(mocker):
    mocker.patch("reporting.settings.DEVELOPMENT_ONLY_REQUIRE_AUTH", True)
    search = mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[]))
    async with _client(frozenset()) as client:
        response = await client.get("/api/v1/search/reports", params={"q": "x"})
    assert response.status_code == 403
    search.assert_not_awaited()


async def test_search_rejects_an_empty_query_and_an_oversized_limit(mocker):
    mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[]))
    async with _client(frozenset({Permission.REPORTS_READ.value})) as client:
        assert (await client.get("/api/v1/search/reports", params={"q": ""})).status_code == 422
        assert (await client.get("/api/v1/search/reports", params={"q": "x", "limit": 51})).status_code == 422
