"""The report search API searches as the caller."""

from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient

from reporting.authnz import CurrentUser, get_current_user
from reporting.authnz.permissions import Permission
from reporting.schema.report_config import ReportListItem, User
from reporting.schema.search import ReportSearchMatch, ReportSearchResult
from tests.unit.cached_app import cached_app

_NOW = "2026-01-01T00:00:00+00:00"


def _client(permissions: frozenset[str]) -> AsyncClient:
    app = cached_app()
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


def _resource(kind: str, section: str, rid: str, score: float = 1.0):
    from reporting.schema.search import ResourceSearchResult

    return ResourceSearchResult(kind=kind, section=section, id=rid, name=rid, updated_at=_NOW, score=score)


_EVERYTHING = frozenset(
    p.value
    for p in (
        Permission.REPORTS_READ,
        Permission.SPACES_READ,
        Permission.WORKFLOWS_READ,
        Permission.TOOLSETS_READ,
        Permission.TOOLS_READ,
        Permission.PLUGINS_READ,
        Permission.CHAT_SCHEDULE,
    )
)


async def test_search_all_searches_only_what_the_caller_may_read(mocker):
    mocker.patch("reporting.settings.CHAT_ENABLED", True)
    mocker.patch("reporting.settings.CHAT_SCHEDULES_ENABLED", True)
    reports = mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[]))
    resources = mocker.patch("reporting.services.report_store.search_resources", AsyncMock(return_value=[]))
    permissions = frozenset({Permission.TOOLSETS_READ.value, Permission.PLUGINS_READ.value})
    async with _client(permissions) as client:
        response = await client.post("/api/v1/search", json={"query": "cve"})
    assert response.status_code == 200
    assert response.json()["sections"] == ["toolsets", "plugins"]
    reports.assert_not_awaited()
    # Tools have their own permission, which this caller lacks.
    resources.assert_awaited_once_with("cve", "alice", ["toolset", "plugin", "skill"], limit=26)


async def test_search_all_covers_every_section_with_every_permission(mocker):
    mocker.patch("reporting.settings.CHAT_ENABLED", True)
    mocker.patch("reporting.settings.CHAT_SCHEDULES_ENABLED", True)
    mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[]))
    resources = mocker.patch("reporting.services.report_store.search_resources", AsyncMock(return_value=[]))
    async with _client(_EVERYTHING) as client:
        response = await client.post("/api/v1/search", json={"query": "cve"})
    assert response.json()["sections"] == ["reports", "spaces", "workflows", "toolsets", "plugins", "scheduled_chats"]
    kinds = resources.await_args.args[2]
    assert kinds == ["space", "subspace", "workflow", "toolset", "tool", "plugin", "skill", "scheduled_chat"]


async def test_search_all_leaves_out_scheduled_chats_when_they_are_off(mocker):
    mocker.patch("reporting.settings.CHAT_SCHEDULES_ENABLED", False)
    mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[]))
    mocker.patch("reporting.services.report_store.search_resources", AsyncMock(return_value=[]))
    async with _client(_EVERYTHING) as client:
        response = await client.post("/api/v1/search", json={"query": "cve"})
    assert "scheduled_chats" not in response.json()["sections"]


async def test_search_all_marks_sections_with_more_than_the_limit(mocker):
    mocker.patch("reporting.services.report_store.search_reports", AsyncMock(return_value=[_hit(), _hit()]))
    found = [
        _resource("space", "spaces", "s1", 0.2),
        _resource("subspace", "spaces", "ss1", 0.9),
        _resource("workflow", "workflows", "w1"),
    ]
    mocker.patch("reporting.services.report_store.search_resources", AsyncMock(return_value=found))
    permissions = frozenset(
        p.value for p in (Permission.REPORTS_READ, Permission.SPACES_READ, Permission.WORKFLOWS_READ)
    )
    async with _client(permissions) as client:
        response = await client.post("/api/v1/search", json={"query": "x", "limit": 1})
    body = response.json()
    assert body["truncated"] == ["reports", "spaces"]
    assert len(body["reports"]) == 1
    # Best first within a section, whatever its kind.
    assert [r["id"] for r in body["resources"]] == ["ss1", "w1"]


async def test_search_all_explains_a_timeout(mocker):
    from reporting.schema.search import SearchTimeoutError

    mocker.patch(
        "reporting.services.report_store.search_reports", AsyncMock(side_effect=SearchTimeoutError("too long"))
    )
    async with _client(frozenset({Permission.REPORTS_READ.value})) as client:
        response = await client.post("/api/v1/search", json={"query": "the"})
    assert response.status_code == 503
    assert response.json()["error"] == "too long"


async def test_suggest_names_only_what_the_caller_may_read(mocker):
    from reporting.schema.search import SearchSuggestion

    suggest = mocker.patch(
        "reporting.services.report_store.suggest",
        AsyncMock(return_value=[SearchSuggestion(kind="report", id="r1", name="Exposure")]),
    )
    permissions = frozenset({Permission.REPORTS_READ.value, Permission.SPACES_READ.value})
    async with _client(permissions) as client:
        response = await client.post("/api/v1/search/suggest", json={"query": "exp", "limit": 5})
        too_long = await client.post("/api/v1/search/suggest", json={"query": "x" * 201})
    assert response.status_code == 200
    assert response.json()["suggestions"][0]["name"] == "Exposure"
    suggest.assert_awaited_once_with("exp", "alice", ["report", "space", "subspace"], limit=5)
    assert too_long.status_code == 422


async def test_a_parent_name_needs_the_parent_permission(mocker):
    """A tool's toolset is named only to a caller who may read toolsets; its id still links (STO-020)."""
    from reporting.schema.search import ResourceSearchResult, SearchSuggestion

    tool = ResourceSearchResult(
        kind="tool",
        section="toolsets",
        id="t1",
        name="get_cve",
        parent_id="ts1",
        parent_name="Secret toolset",
        updated_at=_NOW,
        score=1.0,
    )
    mocker.patch("reporting.services.report_store.search_resources", AsyncMock(return_value=[tool]))
    suggestion = SearchSuggestion(kind="tool", id="t1", name="get_cve", parent_id="ts1", parent_name="Secret toolset")
    mocker.patch("reporting.services.report_store.suggest", AsyncMock(return_value=[suggestion]))

    async with _client(frozenset({Permission.TOOLS_READ.value})) as client:
        found = (await client.post("/api/v1/search", json={"query": "cve"})).json()["resources"]
        suggested = (await client.post("/api/v1/search/suggest", json={"query": "cve"})).json()["suggestions"]
    assert (found[0]["parent_id"], found[0]["parent_name"]) == ("ts1", None)
    assert (suggested[0]["parent_id"], suggested[0]["parent_name"]) == ("ts1", None)

    for item in (tool, suggestion):
        item.parent_name = "Secret toolset"
    readable = frozenset({Permission.TOOLS_READ.value, Permission.TOOLSETS_READ.value})
    async with _client(readable) as client:
        found = (await client.post("/api/v1/search", json={"query": "cve"})).json()["resources"]
    assert found[0]["parent_name"] == "Secret toolset"


async def test_a_failed_suggestion_is_a_503_without_the_terms(mocker):
    from reporting.schema.search import SearchUnavailableError

    mocker.patch(
        "reporting.services.report_store.suggest", AsyncMock(side_effect=SearchUnavailableError("unavailable"))
    )
    async with _client(frozenset({Permission.REPORTS_READ.value})) as client:
        response = await client.post("/api/v1/search/suggest", json={"query": "private words"})
    assert response.status_code == 503
    assert "private" not in response.text
