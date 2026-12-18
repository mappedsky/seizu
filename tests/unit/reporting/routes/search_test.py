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
        response = await client.get("/api/v1/search/reports", params={"query": "load balancers", "limit": 5})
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
        response = await client.get("/api/v1/search/reports", params={"query": "x"})
    assert response.status_code == 403
    search.assert_not_awaited()


async def test_search_rejects_an_empty_query_and_an_oversized_limit(mocker):
    mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[]))
    async with _client(frozenset({Permission.REPORTS_READ.value})) as client:
        for params in ({"query": ""}, {"query": "   "}, {"query": "x" * 501}, {"query": "x", "limit": 51}, {}):
            assert (await client.get("/api/v1/search/reports", params=params)).status_code == 422, params


async def test_a_search_that_times_out_is_a_503_with_advice(mocker):
    from reporting.schema.search import SearchTimeoutError

    mocker.patch(
        "reporting.services.report_store.search_reports",
        AsyncMock(side_effect=SearchTimeoutError("try more specific words")),
    )
    async with _client(frozenset({Permission.REPORTS_READ.value})) as client:
        response = await client.get("/api/v1/search/reports", params={"query": "match"})
    assert response.status_code == 503
    assert "more specific" in response.json()["error"]


async def test_a_search_can_carry_its_terms_in_the_body(mocker):
    """The UI posts, so no URL (and no proxy's access log) ever carries the terms."""
    search = mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[_hit()]))
    async with _client(frozenset({Permission.REPORTS_READ.value})) as client:
        response = await client.post("/api/v1/search/reports", json={"query": " load balancers ", "limit": 5})
        assert response.status_code == 200
        search.assert_awaited_once_with("load balancers", "alice", limit=5)
        assert response.json()["results"][0]["report"]["report_id"] == "r1"
        for body in ({"query": ""}, {"query": "x", "limit": 51}, {"query": "x", "extra": 1}, {}):
            assert (await client.post("/api/v1/search/reports", json=body)).status_code == 422, body


async def test_a_posted_search_requires_reports_read(mocker):
    mocker.patch("reporting.settings.DEVELOPMENT_ONLY_REQUIRE_AUTH", True)
    search = mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[]))
    async with _client(frozenset()) as client:
        response = await client.post("/api/v1/search/reports", json={"query": "x"})
    assert response.status_code == 403
    search.assert_not_awaited()
