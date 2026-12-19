from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient

from reporting.authnz import CurrentUser, get_current_user
from reporting.authnz.permissions import ALL_PERMISSIONS
from reporting.schema.report_config import User
from tests.unit.cached_app import cached_app

_FAKE_USER = User(
    user_id="uid1",
    sub="sub123",
    iss="https://idp.example.com",
    email="alice@example.com",
    display_name="Alice Smith",
    created_at="2024-01-01T00:00:00+00:00",
    last_login="2024-01-01T00:00:00+00:00",
)

_FAKE_CURRENT_USER = CurrentUser(user=_FAKE_USER, jwt_claims={}, permissions=ALL_PERMISSIONS)
_UNPRIVILEGED_CURRENT_USER = CurrentUser(user=_FAKE_USER, jwt_claims={}, permissions=frozenset())


def _make_app(get_user_return=_FAKE_USER):
    app = cached_app()
    app.dependency_overrides[get_current_user] = lambda: _FAKE_CURRENT_USER
    return app, get_user_return


async def test_get_user_success(mocker):
    mocker.patch(
        "reporting.routes.users.report_store.get_user",
        new=AsyncMock(return_value=_FAKE_USER),
    )
    app, _ = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/users/uid1")
    assert ret.status_code == 200
    assert ret.json()["user_id"] == "uid1"
    assert ret.json()["email"] == "alice@example.com"
    assert ret.json()["display_name"] == "Alice Smith"
    assert ret.json()["sub"] == "sub123"
    assert ret.json()["iss"] == "https://idp.example.com"
    assert ret.json()["archived_at"] is None


async def test_get_user_not_found(mocker):
    mocker.patch(
        "reporting.routes.users.report_store.get_user",
        new=AsyncMock(return_value=None),
    )
    app, _ = _make_app(get_user_return=None)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/users/nonexistent")
    assert ret.status_code == 404


async def test_get_user_requires_users_read_permission():
    app = cached_app()
    app.dependency_overrides[get_current_user] = lambda: _UNPRIVILEGED_CURRENT_USER
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/users/uid1")
    assert ret.status_code == 403
