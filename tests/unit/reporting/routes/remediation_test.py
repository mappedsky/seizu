"""The read-only remediation tracking API."""

from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from reporting.authnz import CurrentUser, get_current_user
from reporting.schema.remediation import RemediationEvent, RemediationPullRequest
from reporting.schema.report_config import User
from tests.unit.cached_app import cached_app

_NOW = "2026-01-01T00:00:00+00:00"


def _user(permissions: set[str]) -> CurrentUser:
    return CurrentUser(
        user=User(user_id="u1", sub="s", iss="i", created_at=_NOW, last_login=_NOW),
        jwt_claims={},
        permissions=frozenset(permissions),
    )


def _row() -> RemediationPullRequest:
    return RemediationPullRequest(
        remediation_id="rem-1",
        github_host="github.com",
        repo="org/app",
        pr_number=4,
        pr_url="https://github.com/org/app/pull/4",
        package="requests",
        cve_ids=["CVE-2026-1"],
        created_at=_NOW,
        updated_at=_NOW,
    )


@pytest.fixture
def app():
    application = cached_app()
    application.dependency_overrides[get_current_user] = lambda: _user({"workflows:read"})
    return application


async def _get(app, path: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(path)


async def test_list_filters_and_returns_rows(app, mocker):
    listing = mocker.patch(
        "reporting.services.report_store.list_remediation_pull_requests", AsyncMock(return_value=[_row()])
    )

    resp = await _get(app, "/api/v1/remediation/pull-requests?state=open&state=merged&repo=org/app&limit=5")

    assert resp.status_code == 200
    assert resp.json()["pull_requests"][0]["remediation_id"] == "rem-1"
    assert listing.await_args.kwargs == {"repo": "org/app", "package": None, "states": ["open", "merged"], "limit": 5}


async def test_detail_includes_events(app, mocker):
    mocker.patch("reporting.services.report_store.get_remediation_pull_request", AsyncMock(return_value=_row()))
    mocker.patch(
        "reporting.services.report_store.list_remediation_events",
        AsyncMock(
            return_value=[RemediationEvent(event_id="e1", remediation_id="rem-1", kind="opened", created_at=_NOW)]
        ),
    )

    resp = await _get(app, "/api/v1/remediation/pull-requests/rem-1")

    assert resp.status_code == 200
    assert [event["kind"] for event in resp.json()["events"]] == ["opened"]


async def test_detail_is_404_for_an_unknown_row(app, mocker):
    mocker.patch("reporting.services.report_store.get_remediation_pull_request", AsyncMock(return_value=None))

    assert (await _get(app, "/api/v1/remediation/pull-requests/nope")).status_code == 404


async def test_an_unknown_state_is_rejected(app, mocker):
    mocker.patch("reporting.services.report_store.list_remediation_pull_requests", AsyncMock(return_value=[]))

    assert (await _get(app, "/api/v1/remediation/pull-requests?state=bogus")).status_code == 422


async def test_reading_needs_workflows_read(app, mocker):
    app.dependency_overrides[get_current_user] = lambda: _user(set())
    listing = mocker.patch("reporting.services.report_store.list_remediation_pull_requests", AsyncMock())

    assert (await _get(app, "/api/v1/remediation/pull-requests")).status_code == 403
    listing.assert_not_awaited()
