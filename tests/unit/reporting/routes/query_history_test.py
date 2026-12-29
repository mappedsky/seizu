from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from reporting.authnz import CurrentUser, get_current_user
from reporting.authnz.permissions import ALL_PERMISSIONS, Permission
from reporting.schema.report_config import QueryHistoryItem, QueryHistoryThread, User
from tests.unit.cached_app import cached_app

_FAKE_USER = User(
    user_id="test-user-id",
    sub="sub123",
    iss="https://idp.example.com",
    email="test@example.com",
    created_at="2024-01-01T00:00:00+00:00",
    last_login="2024-01-01T00:00:00+00:00",
)

_OTHER_USER = User(
    user_id="other-user-id",
    sub="sub456",
    iss="https://idp.example.com",
    email="other@example.com",
    created_at="2024-01-01T00:00:00+00:00",
    last_login="2024-01-01T00:00:00+00:00",
)

_FAKE_CURRENT_USER = CurrentUser(user=_FAKE_USER, jwt_claims={}, permissions=ALL_PERMISSIONS)
_OTHER_CURRENT_USER = CurrentUser(user=_OTHER_USER, jwt_claims={}, permissions=ALL_PERMISSIONS)
_UNPRIVILEGED_CURRENT_USER = CurrentUser(user=_FAKE_USER, jwt_claims={}, permissions=frozenset())


def _make_app(current_user: CurrentUser = _FAKE_CURRENT_USER) -> object:
    app = cached_app()
    app.dependency_overrides[get_current_user] = lambda: current_user
    return app


def _make_history_item(
    history_id: str = "123",
    user_id: str = "test-user-id",
    query: str = "MATCH (n) RETURN n LIMIT 1",
    executed_at: str = "2024-01-01T00:00:00+00:00",
) -> QueryHistoryItem:
    return QueryHistoryItem(
        history_id=history_id,
        user_id=user_id,
        query=query,
        executed_at=executed_at,
    )


async def test_list_query_history_empty(mocker):
    mocker.patch(
        "reporting.routes.query_history.report_store.list_query_history",
        new=AsyncMock(return_value=([], 0)),
    )

    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history")

    assert ret.status_code == 200
    body = ret.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["page"] == 1
    assert body["per_page"] == 20


async def test_list_query_history_returns_items(mocker):
    item = _make_history_item()
    mocker.patch(
        "reporting.routes.query_history.report_store.list_query_history",
        new=AsyncMock(return_value=([item], 1)),
    )

    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history")

    assert ret.status_code == 200
    body = ret.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["history_id"] == "123"
    assert body["items"][0]["query"] == "MATCH (n) RETURN n LIMIT 1"
    assert body["total"] == 1


async def test_list_query_history_pagination_params(mocker):
    mock_list = mocker.patch(
        "reporting.routes.query_history.report_store.list_query_history",
        new=AsyncMock(return_value=([], 0)),
    )

    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history?page=2&per_page=10")

    assert ret.status_code == 200
    body = ret.json()
    assert body["page"] == 2
    assert body["per_page"] == 10
    mock_list.assert_awaited_once_with(
        user_id="test-user-id",
        page=2,
        per_page=10,
        thread_id=None,
        before=None,
    )


async def test_list_query_history_scoped_to_current_user(mocker):
    """The route must pass the current user's ID, not any other user's."""
    mock_list = mocker.patch(
        "reporting.routes.query_history.report_store.list_query_history",
        new=AsyncMock(return_value=([], 0)),
    )

    # Use a different authenticated user.
    app = _make_app(current_user=_OTHER_CURRENT_USER)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.get("/api/v1/query-history")

    mock_list.assert_awaited_once_with(
        user_id="other-user-id",
        page=1,
        per_page=20,
        thread_id=None,
        before=None,
    )


async def test_list_query_history_invalid_page(mocker):

    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history?page=0")

    assert ret.status_code == 422


async def test_list_query_history_per_page_too_large(mocker):

    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history?per_page=101")

    assert ret.status_code == 422


@pytest.mark.parametrize("per_page", [1, 20, 100])
async def test_list_query_history_valid_per_page_values(mocker, per_page):
    mocker.patch(
        "reporting.routes.query_history.report_store.list_query_history",
        new=AsyncMock(return_value=([], 0)),
    )

    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get(f"/api/v1/query-history?per_page={per_page}")

    assert ret.status_code == 200


async def test_list_query_history_requires_query_history_read_permission():
    app = _make_app(current_user=_UNPRIVILEGED_CURRENT_USER)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history")
    assert ret.status_code == 403


async def test_get_query_history_item_returns_item(mocker):
    item = _make_history_item()
    mocker.patch(
        "reporting.routes.query_history.report_store.get_query_history_item",
        new=AsyncMock(return_value=item),
    )

    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history/123")

    assert ret.status_code == 200
    body = ret.json()
    assert body["history_id"] == "123"
    assert body["query"] == "MATCH (n) RETURN n LIMIT 1"


async def test_get_query_history_item_not_found(mocker):
    mocker.patch(
        "reporting.routes.query_history.report_store.get_query_history_item",
        new=AsyncMock(return_value=None),
    )

    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history/nonexistent")

    assert ret.status_code == 404


async def test_get_query_history_item_scoped_to_current_user(mocker):
    mock_get = mocker.patch(
        "reporting.routes.query_history.report_store.get_query_history_item",
        new=AsyncMock(return_value=None),
    )

    app = _make_app(current_user=_OTHER_CURRENT_USER)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.get("/api/v1/query-history/123")

    mock_get.assert_awaited_once_with(user_id="other-user-id", history_id="123")


async def test_get_query_history_item_requires_permission():
    app = _make_app(current_user=_UNPRIVILEGED_CURRENT_USER)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-history/123")
    assert ret.status_code == 403


_THREAD_ID = "0199b1c4-0000-7000-8000-000000000001"


def _make_thread(title: str = "Every node") -> QueryHistoryThread:
    return QueryHistoryThread(
        thread_id=_THREAD_ID,
        user_id="test-user-id",
        title=title,
        created_at="2024-01-01T00:00:00+00:00",
        updated_at="2024-01-02T00:00:00+00:00",
        entry_count=2,
        latest=_make_history_item(),
    )


async def test_list_query_history_narrows_to_a_thread(mocker):
    mock_list = mocker.patch(
        "reporting.routes.query_history.report_store.list_query_history",
        new=AsyncMock(return_value=([], 0)),
    )
    async with AsyncClient(transport=ASGITransport(app=_make_app()), base_url="http://test") as client:
        ret = await client.get(f"/api/v1/query-history?thread_id={_THREAD_ID}&before={_THREAD_ID}")
        malformed = await client.get("/api/v1/query-history?thread_id=nope")

    assert ret.status_code == 200
    assert malformed.status_code == 422
    mock_list.assert_awaited_once_with(
        user_id="test-user-id", page=1, per_page=20, thread_id=_THREAD_ID, before=_THREAD_ID
    )


async def test_list_query_threads_scoped_to_current_user(mocker):
    mock_list = mocker.patch(
        "reporting.routes.query_history.report_store.list_query_history_threads",
        new=AsyncMock(return_value=([_make_thread()], 1)),
    )
    async with AsyncClient(transport=ASGITransport(app=_make_app()), base_url="http://test") as client:
        ret = await client.get("/api/v1/query-threads?page=2&per_page=5")

    assert ret.status_code == 200
    assert ret.json()["total"] == 1
    assert ret.json()["items"][0]["title"] == "Every node"
    assert ret.json()["items"][0]["latest"]["history_id"] == "123"
    mock_list.assert_awaited_once_with(user_id="test-user-id", page=2, per_page=5)


async def test_rename_query_thread(mocker):
    rename = mocker.patch(
        "reporting.routes.query_history.report_store.rename_query_history_thread",
        new=AsyncMock(return_value=_make_thread("Mine")),
    )
    async with AsyncClient(transport=ASGITransport(app=_make_app()), base_url="http://test") as client:
        ret = await client.patch(f"/api/v1/query-threads/{_THREAD_ID}", json={"title": "  Mine "})

    assert ret.status_code == 200
    assert ret.json()["title"] == "Mine"
    rename.assert_awaited_once_with(user_id="test-user-id", thread_id=_THREAD_ID, title="Mine")


async def test_rename_unknown_query_thread_is_not_found(mocker):
    mocker.patch(
        "reporting.routes.query_history.report_store.rename_query_history_thread",
        new=AsyncMock(return_value=None),
    )
    async with AsyncClient(transport=ASGITransport(app=_make_app()), base_url="http://test") as client:
        ret = await client.patch(f"/api/v1/query-threads/{_THREAD_ID}", json={"title": "Mine"})

    assert ret.status_code == 404


@pytest.mark.parametrize("title", ["", "   ", "x" * 201])
async def test_rename_query_thread_rejects_a_bad_title(title):
    async with AsyncClient(transport=ASGITransport(app=_make_app()), base_url="http://test") as client:
        ret = await client.patch(f"/api/v1/query-threads/{_THREAD_ID}", json={"title": title})

    assert ret.status_code == 422


@pytest.mark.parametrize("held", [frozenset(), {Permission.QUERY_HISTORY_READ.value}, {Permission.QUERY_EXECUTE.value}])
async def test_query_thread_routes_require_both_permissions(held):
    app = _make_app(current_user=CurrentUser(user=_FAKE_USER, jwt_claims={}, permissions=frozenset(held)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listed = await client.get("/api/v1/query-threads")
        renamed = await client.patch(f"/api/v1/query-threads/{_THREAD_ID}", json={"title": "Mine"})

    assert listed.status_code == 403
    assert renamed.status_code == 403
