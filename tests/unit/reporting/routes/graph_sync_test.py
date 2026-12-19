"""The graph sync admin API: admin-only, and enabling requires an acknowledgement."""

from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from reporting.authnz import CurrentUser, get_current_user
from reporting.authnz.permissions import ADMIN_PERMISSIONS, EDITOR_PERMISSIONS
from reporting.schema.graph_sync import GraphSyncDatasetState
from reporting.schema.rbac import RoleItem
from reporting.schema.report_config import User
from tests.unit.cached_app import cached_app

_NOW = "2026-01-01T00:00:00+00:00"


def _user(permissions: frozenset[str]) -> CurrentUser:
    return CurrentUser(
        user=User(user_id="admin-1", sub="s", iss="i", created_at=_NOW, last_login=_NOW),
        jwt_claims={},
        permissions=permissions,
    )


def _app(permissions) -> object:
    with patch("reporting.settings.GRAPH_SYNC_ENABLED", True):
        application = cached_app()
    application.dependency_overrides[get_current_user] = lambda: _user(frozenset(p.value for p in permissions))
    return application


@pytest.fixture
def store(mocker):
    mocker.patch("reporting.settings.DEVELOPMENT_ONLY_REQUIRE_AUTH", True)
    return {
        "list_graph_sync_datasets": mocker.patch(
            "reporting.services.report_store.list_graph_sync_datasets",
            AsyncMock(return_value=[GraphSyncDatasetState(dataset="reports", enabled=True, acknowledged_by="a")]),
        ),
        "count_graph_sync_events": mocker.patch(
            "reporting.services.report_store.count_graph_sync_events", AsyncMock(return_value=4)
        ),
        "list_roles": mocker.patch(
            "reporting.services.report_store.list_roles",
            AsyncMock(
                return_value=[
                    RoleItem(
                        role_id="1",
                        name="analyst",
                        permissions=["query:execute"],
                        created_at=_NOW,
                        updated_at=_NOW,
                        created_by="u",
                    ),
                    RoleItem(
                        role_id="2",
                        name="reader",
                        permissions=["reports:read"],
                        created_at=_NOW,
                        updated_at=_NOW,
                        created_by="u",
                    ),
                ]
            ),
        ),
        "set_graph_sync_dataset": mocker.patch("reporting.services.report_store.set_graph_sync_dataset", AsyncMock()),
        "request_graph_sync_reconcile": mocker.patch(
            "reporting.services.report_store.request_graph_sync_reconcile", AsyncMock()
        ),
    }


async def _call(app, method: str, path: str, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_status_lists_every_dataset_and_who_can_read_the_graph(store):
    resp = await _call(_app(ADMIN_PERMISSIONS), "GET", "/api/v1/graph-sync")
    assert resp.status_code == 200
    body = resp.json()
    assert body["pending_events"] == 4
    by_name = {d["dataset"]: d for d in body["datasets"]}
    assert set(by_name) == {"reports", "spaces", "workflows", "toolsets", "skills", "remediations"}
    assert by_name["reports"]["enabled"] is True
    assert by_name["spaces"]["enabled"] is False
    assert any("Private reports" in item for item in by_name["reports"]["never_synced"])
    # Editors can run Cypher; viewers cannot; a custom role with query:execute can.
    assert body["graph_readers"] == ["seizu-editor", "seizu-admin", "analyst"]


@pytest.mark.parametrize(
    ("method", "path", "json"),
    [
        ("GET", "/api/v1/graph-sync", None),
        ("PUT", "/api/v1/graph-sync/datasets/reports", {"enabled": False}),
        ("POST", "/api/v1/graph-sync/datasets/reports/reconcile", None),
    ],
)
async def test_editors_cannot_see_or_change_graph_sync(store, method, path, json):
    resp = await _call(_app(EDITOR_PERMISSIONS), method, path, json=json)
    assert resp.status_code == 403
    store["set_graph_sync_dataset"].assert_not_awaited()


async def test_enabling_without_acknowledging_the_exposure_is_refused(store):
    resp = await _call(_app(ADMIN_PERMISSIONS), "PUT", "/api/v1/graph-sync/datasets/reports", json={"enabled": True})
    assert resp.status_code == 400
    assert "acknowledge_exposure" in resp.json()["error"]
    store["set_graph_sync_dataset"].assert_not_awaited()


async def test_enabling_with_the_acknowledgement_records_the_admin(store):
    resp = await _call(
        _app(ADMIN_PERMISSIONS),
        "PUT",
        "/api/v1/graph-sync/datasets/reports",
        json={"enabled": True, "acknowledge_exposure": True},
    )
    assert resp.status_code == 200
    store["set_graph_sync_dataset"].assert_awaited_once_with("reports", True, "admin-1")


async def test_disabling_needs_no_acknowledgement(store):
    resp = await _call(_app(ADMIN_PERMISSIONS), "PUT", "/api/v1/graph-sync/datasets/reports", json={"enabled": False})
    assert resp.status_code == 200
    store["set_graph_sync_dataset"].assert_awaited_once_with("reports", False, "admin-1")


async def test_unknown_datasets_are_404(store):
    app = _app(ADMIN_PERMISSIONS)
    put = await _call(app, "PUT", "/api/v1/graph-sync/datasets/chat_sessions", json={"enabled": False})
    post = await _call(app, "POST", "/api/v1/graph-sync/datasets/chat_sessions/reconcile")
    assert (put.status_code, post.status_code) == (404, 404)
    store["set_graph_sync_dataset"].assert_not_awaited()
    store["request_graph_sync_reconcile"].assert_not_awaited()


async def test_reconcile_queues_a_dataset_reconcile(store):
    resp = await _call(_app(ADMIN_PERMISSIONS), "POST", "/api/v1/graph-sync/datasets/spaces/reconcile")
    assert resp.status_code == 202
    store["request_graph_sync_reconcile"].assert_awaited_once_with("spaces")


def test_the_api_is_not_mounted_while_graph_sync_is_off(mocker):
    mocker.patch("reporting.settings.GRAPH_SYNC_ENABLED", False)
    paths = {getattr(route, "path", None) for route in cached_app().routes}
    assert not {p for p in paths if p and p.startswith("/api/v1/graph-sync")}


@pytest.mark.parametrize(
    ("state", "pending"),
    [
        # Disabled after being enabled; no purge has confirmed the graph empty yet.
        ({"enabled": False, "acknowledged_at": "t", "node_count": 12}, True),
        # A purge failed before ever counting: still pending.
        ({"enabled": False, "acknowledged_at": "t", "node_count": None}, True),
        # A purge recorded zero nodes: done.
        ({"enabled": False, "acknowledged_at": "t", "node_count": 0}, False),
        # Never enabled: nothing to purge.
        ({"enabled": False, "acknowledged_at": None, "node_count": None}, False),
        ({"enabled": True, "acknowledged_at": "t", "node_count": 12}, False),
    ],
)
async def test_a_disabled_dataset_shows_purge_pending_until_a_purge_confirms_it(store, state, pending):
    store["list_graph_sync_datasets"].return_value = [GraphSyncDatasetState(dataset="reports", **state)]
    resp = await _call(_app(ADMIN_PERMISSIONS), "GET", "/api/v1/graph-sync")
    by_name = {d["dataset"]: d for d in resp.json()["datasets"]}
    assert by_name["reports"]["purge_pending"] is pending
