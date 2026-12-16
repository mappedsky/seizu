"""Tests for remediation lifecycle tracking against a real (SQLite) report store."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel

from reporting.schema.remediation import RemediationFork, RemediationPullRequest
from reporting.services import remediation_tracking, report_store
from reporting.services.report_store import sql as sql_module
from reporting.services.report_store.sql import SQLModelReportStore
from reporting.temporal_workflows.shared import PrCiCheck, PrCiStatusResult

_NOW = "2026-01-01T00:00:00+00:00"


@pytest.fixture(autouse=True)
async def store(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tracking.db'}", poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    instance = SQLModelReportStore()
    with (
        patch.object(sql_module, "_get_engine", return_value=engine),
        patch.object(report_store, "_store", instance),
        patch("reporting.settings.REMEDIATION_GITHUB_HOST", "github.com"),
    ):
        yield instance
    await engine.dispose()


def _row(**updates: Any) -> RemediationPullRequest:
    values: dict[str, Any] = {
        "remediation_id": report_store.get_store().generate_id(),
        "github_host": "github.com",
        "repo": "org/app",
        "pr_number": 1,
        "pr_url": "https://github.com/org/app/pull/1",
        "base_branch": "main",
        "head_repo": "org/app",
        "head_branch": "seizu/dependency-update/pip-requests-2.31.0",
        "ecosystem": "pip",
        "package": "requests",
        "to_version": "2.31.0",
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    values.update(updates)
    return RemediationPullRequest.model_validate(values)


async def _record(**updates: Any) -> RemediationPullRequest:
    return await report_store.record_remediation_pull_request(_row(**updates))


def _pull(number: int, *, state: str = "open", merged: bool = False, **extra: Any) -> dict[str, Any]:
    return {
        "number": number,
        "html_url": f"https://github.com/org/app/pull/{number}",
        "node_id": f"PR_{number}",
        "state": state,
        "merged": merged,
        "title": "Bump requests from 2.28.0 to 2.32.4",
        "user": {"login": "bot"},
        "head": {
            "sha": f"sha{number}",
            "ref": "seizu/dependency-update/pip-requests-2.32.4",
            "repo": {"full_name": "bot/app"},
        },
        "base": {"ref": "main"},
        **extra,
    }


@pytest.fixture
def github(mocker):
    """GitHub pulls keyed by number; every PR is open unless a test says otherwise."""
    pulls: dict[int, dict[str, Any]] = {}

    async def fetch_pull(repo: str, number: int) -> dict[str, Any]:
        return pulls.get(number) or _pull(number)

    mocker.patch("reporting.services.github_checks.fetch_pull", side_effect=fetch_pull)
    mocker.patch("reporting.services.github_checks.token_login", AsyncMock(return_value="bot"))
    close = mocker.patch("reporting.services.github_checks.close_pull", AsyncMock())
    return type("GitHub", (), {"pulls": pulls, "close": close})


# --- versions ----------------------------------------------------------------


def test_compare_versions_orders_pep440_and_other_ecosystems():
    assert remediation_tracking.compare_versions("2.10.0", "2.9.0") > 0
    assert remediation_tracking.compare_versions("1.0.0rc1", "1.0.0") < 0
    assert remediation_tracking.compare_versions("1.2.3", "1.2.3") == 0
    # Not PEP 440: the numeric fallback still orders them.
    assert remediation_tracking.compare_versions("4.17.21-beta", "4.17.3") > 0


def test_highest_version():
    assert remediation_tracking.highest_version(["2.9.0", "2.10.0", " "]) == "2.10.0"
    assert remediation_tracking.highest_version([]) is None


# --- decide ------------------------------------------------------------------


async def _decide(target: str | None = "2.32.4", branch: str = "seizu/dependency-update/pip-requests-2.32.4"):
    return await remediation_tracking.decide(
        repo="org/app", ecosystem="pip", package="requests", target_version=target, branch_name=branch
    )


async def test_decide_runs_when_nothing_is_tracked(github):
    decision = await _decide()
    assert decision.run is True
    assert decision.supersedes == []


async def test_decide_converges_on_an_open_pr_for_the_same_version(github):
    existing = await _record(to_version="2.32.4", pr_number=5, pr_url="https://github.com/org/app/pull/5")

    decision = await _decide()

    assert (decision.run, decision.reason) == (False, "open_pr")
    assert decision.existing.remediation_id == existing.remediation_id


async def test_decide_matches_the_repository_and_package_case_insensitively(github):
    await _record(repo="Org/App", package="Requests", to_version="2.32.4")

    assert (await _decide()).reason == "open_pr"


async def test_decide_converges_on_an_open_pr_for_a_newer_version(github):
    await _record(to_version="2.33.0")

    decision = await _decide()

    assert (decision.run, decision.reason) == (False, "newer_open_pr")


async def test_decide_supersedes_an_open_pr_for_an_older_version(github):
    older = await _record(to_version="2.31.0")

    decision = await _decide()

    assert decision.run is True
    assert [row.remediation_id for row in decision.supersedes] == [older.remediation_id]


async def test_decide_respects_a_maintainers_close_of_the_same_version(github):
    await _record(to_version="2.32.4", state="closed")

    decision = await _decide()

    assert (decision.run, decision.reason) == (False, "declined")


async def test_decide_allows_a_newer_version_after_a_maintainers_close(github):
    await _record(to_version="2.31.0", state="closed")

    assert (await _decide()).run is True


async def test_decide_skips_when_the_same_or_a_newer_version_merged(github):
    await _record(to_version="2.33.0", state="merged")

    decision = await _decide()

    assert (decision.run, decision.reason) == (False, "merged")


async def test_decide_reruns_a_version_whose_pr_was_closed_as_unneeded(github):
    # The vulnerability went away, then came back: Seizu's own closure is not
    # a maintainer's "no".
    await _record(to_version="2.32.4", state="unneeded")

    assert (await _decide()).run is True


async def test_decide_refreshes_open_rows_from_github_first(github):
    row = await _record(to_version="2.32.4", pr_number=5)
    github.pulls[5] = _pull(5, state="closed", merged=True)

    decision = await _decide()

    assert (decision.run, decision.reason) == (False, "merged")
    stored = await report_store.get_remediation_pull_request(row.remediation_id)
    assert stored.state == "merged"
    events = await report_store.list_remediation_events(row.remediation_id)
    assert [event.kind for event in events] == ["merged"]


async def test_decide_ignores_another_ecosystem(github):
    await _record(ecosystem="npm", to_version="2.32.4")

    assert (await _decide()).run is True


async def test_decide_without_a_version_keeps_a_versioned_open_pr(github):
    await _record(to_version="2.31.0")

    decision = await _decide(target=None, branch="seizu/dependency-update/pip-requests-0123456789")

    assert (decision.run, decision.reason) == (False, "newer_open_pr")


async def test_decide_without_a_version_matches_on_the_branch(github):
    await _record(to_version=None, head_branch="seizu/dependency-update/pip-requests-0123456789")

    decision = await _decide(target=None, branch="seizu/dependency-update/pip-requests-0123456789")

    assert decision.reason == "open_pr"


# --- record / supersede ------------------------------------------------------------


def _identity() -> remediation_tracking.RunIdentity:
    return remediation_tracking.RunIdentity(
        creator_user_id="user-1", scheduled_query_id="sq-1", workflow_id="wf", workflow_run_id="run", activity_id="7"
    )


async def _record_from_github(
    number: int, cve_ids: list[str], event: str = "opened", open_vulnerabilities_cypher: str = ""
) -> RemediationPullRequest:
    return await remediation_tracking.record_pull_request(
        repo="org/app",
        pr_url=f"https://github.com/org/app/pull/{number}",
        ecosystem="pip",
        package="requests",
        to_version="2.32.4",
        cve_ids=cve_ids,
        identity=_identity(),
        event=event,
        open_vulnerabilities_cypher=open_vulnerabilities_cypher,
    )


async def test_record_pull_request_reads_the_pr_from_github(github):
    row = await _record_from_github(9, ["CVE-2"])

    assert row.pr_number == 9
    assert row.head_repo == "bot/app"
    assert row.head_branch == "seizu/dependency-update/pip-requests-2.32.4"
    assert row.head_sha == "sha9"
    assert row.from_version == "2.28.0"
    assert row.to_version == "2.32.4"
    assert row.creator_user_id == "user-1"
    assert row.workflow_run_id == "run"
    events = await report_store.list_remediation_events(row.remediation_id)
    assert [event.kind for event in events] == ["opened"]


async def test_recording_the_same_pr_again_converges_on_one_row(github):
    first = await _record_from_github(9, ["CVE-2"])
    await report_store.record_remediation_fix_attempt(first.remediation_id, "sha9")
    second = await _record_from_github(9, ["CVE-1"], event="adopted")

    assert second.remediation_id == first.remediation_id
    assert second.cve_ids == ["CVE-1", "CVE-2"]
    # The fix budget accumulated so far survives a re-recording.
    assert second.ci_fix_attempts == 1
    rows = await report_store.list_remediation_pull_requests(repo="org/app")
    assert len(rows) == 1


async def test_record_pull_request_refuses_a_pr_remediation_did_not_open(github):
    github.pulls[9] = _pull(9, user={"login": "someone-else"})

    with pytest.raises(remediation_tracking.NotRemediationPullRequest, match="someone-else"):
        await _record_from_github(9, ["CVE-2"])

    assert await report_store.list_remediation_pull_requests(repo="org/app") == []


@pytest.mark.parametrize(
    ("author", "head_repo", "fork_org", "recorded_fork", "owned"),
    [
        ("bot", "org/app", "", None, True),  # a branch on the target itself
        ("bot", "bot/app", "", None, True),  # the token account's fork
        ("bot", "forks/app", "forks", None, True),  # the configured fork org's
        ("bot", "old-org/app-1", "", "old-org/app-1", True),  # a recorded fork
        ("Bot", "ORG/app", "", None, True),  # logins and names are case-insensitive
        ("someone-else", "bot/app", "", None, False),  # another author
        ("bot", "someone-else/app", "", None, False),  # another account's branch
        ("bot", "old-org/app", "", "old-org/app-1", False),  # not the recorded fork
    ],
)
async def test_ownership_problem(github, mocker, author, head_repo, fork_org, recorded_fork, owned):
    mocker.patch("reporting.settings.REMEDIATION_FORK_ORG", fork_org)
    if recorded_fork:
        await report_store.put_remediation_fork(
            RemediationFork(
                github_host="github.com",
                repo="org/app",
                fork_owner=recorded_fork.split("/")[0],
                fork_full_name=recorded_fork,
                created_at=_NOW,
                verified_at=_NOW,
            )
        )
    pull = _pull(9, user={"login": author}, head={"sha": "s", "ref": "b", "repo": {"full_name": head_repo}})

    problem = await remediation_tracking.ownership_problem("org/app", pull)

    assert (problem is None) is owned


async def test_first_owned_pull_request_skips_what_someone_else_opened(github):
    github.pulls[8] = _pull(8, user={"login": "someone-else"})
    urls = ["https://github.com/org/app/pull/8", "https://github.com/org/app/pull/9"]

    assert await remediation_tracking.first_owned_pull_request("org/app", urls) == urls[1]
    assert await remediation_tracking.first_owned_pull_request("org/app", urls[:1]) is None


async def test_ownership_problem_when_the_head_repository_is_gone(github):
    pull = _pull(9, head={"sha": "s", "ref": "b", "repo": None})

    assert "no longer exists" in (await remediation_tracking.ownership_problem("org/app", pull) or "")


async def test_decide_sees_every_tracked_pr_for_the_package(github, mocker):
    """No row limit: an older open PR beyond any page must still stop a duplicate."""
    await _record(pr_number=1, to_version="2.32.4", state="open")
    listing = mocker.spy(report_store, "list_remediation_pull_requests")

    decision = await remediation_tracking.decide(
        repo="org/app", ecosystem="pip", package="requests", target_version="2.32.4", branch_name="b"
    )

    assert decision.reason == "open_pr"
    assert listing.call_args.kwargs["limit"] is None
    assert set(listing.call_args.kwargs["states"]) == {"open", "merged", "closed"}


async def test_listing_least_recently_reconciled_first(github):
    # The store stamps created_at, so insertion order is creation order.
    await _record(remediation_id="recent", pr_number=1, reconciled_at="2026-03-01T00:00:00+00:00")
    await _record(remediation_id="never-older", pr_number=4, reconciled_at=None)
    await _record(remediation_id="stale", pr_number=3, reconciled_at="2026-01-02T00:00:00+00:00")
    await _record(remediation_id="never", pr_number=2, reconciled_at=None)

    rows = await report_store.list_remediation_pull_requests(order="least_recently_reconciled", limit=None)
    assert [row.remediation_id for row in rows] == ["never-older", "never", "stale", "recent"]
    rows = await report_store.list_remediation_pull_requests(order="least_recently_reconciled", limit=2)
    assert [row.remediation_id for row in rows] == ["never-older", "never"]


async def test_supersede_closes_the_old_pr_with_a_link_and_no_cve(github):
    old = await _record(pr_number=3, pr_url="https://github.com/org/app/pull/3", cve_ids=["CVE-2026-1"])
    new = await _record_from_github(9, ["CVE-2026-2"])

    failed = await remediation_tracking.supersede([old], new)

    assert failed == []
    repo, number, comment = github.close.await_args.args
    assert (repo, number) == ("org/app", 3)
    assert new.pr_url in comment
    assert "CVE" not in comment
    stored = await report_store.get_remediation_pull_request(old.remediation_id)
    assert stored.state == "superseded"
    assert stored.superseded_by == new.remediation_id
    # A later refresh reads GitHub's "closed" as Seizu's own closure.
    github.pulls[3] = _pull(3, state="closed")
    assert (await remediation_tracking.refresh_state(stored)).state == "superseded"


async def test_supersede_reopens_the_row_when_github_refuses_the_close(github):
    old = await _record(pr_number=3, pr_url="https://github.com/org/app/pull/3")
    new = await _record_from_github(9, [])
    github.close.side_effect = RuntimeError("403")

    failed = await remediation_tracking.supersede([old], new)

    assert failed == ["https://github.com/org/app/pull/3"]
    stored = await report_store.get_remediation_pull_request(old.remediation_id)
    assert stored.state == "open"
    assert stored.superseded_by is None


async def test_close_unneeded_closes_with_a_routine_comment(github):
    row = await _record(pr_number=3, pr_url="https://github.com/org/app/pull/3")

    assert await remediation_tracking.close_unneeded(row) is True

    comment = github.close.await_args.args[2]
    assert "no longer needed" in comment
    assert "CVE" not in comment and "vulnerab" not in comment.lower()
    stored = await report_store.get_remediation_pull_request(row.remediation_id)
    assert stored.state == "unneeded"
    assert stored.closed_at


# --- CI observation ------------------------------------------------------------


async def test_observe_ci_records_state_and_an_event_on_change(github):
    row = await _record()
    status = PrCiStatusResult(
        state="failure", head_sha="h2", failing=[PrCiCheck(name="tests")], mergeable_state="clean"
    )

    updated = await remediation_tracking.observe_ci(row, status)
    again = await remediation_tracking.observe_ci(updated, status)

    assert (again.ci_state, again.head_sha, again.mergeable_state) == ("failure", "h2", "clean")
    assert again.reconciled_at
    events = await report_store.list_remediation_events(row.remediation_id)
    assert [event.kind for event in events] == ["ci_failure"]
    assert events[0].detail["failing"] == ["tests"]


async def test_observe_ci_records_a_maintainers_close(github):
    row = await _record()

    updated = await remediation_tracking.observe_ci(row, PrCiStatusResult(state="closed"))

    assert updated.state == "closed"
    assert updated.closed_at


# --- vulnerability_still_open ------------------------------------------------------


_OPEN_QUERY = "MATCH (s:SecurityIssue) RETURN count(s)"


@pytest.fixture
def validator(mocker):
    """The read-only validator, passing by default; verdicts are not cached across tests."""
    from reporting.services.query_validator import ValidationResult

    mocker.patch.dict(remediation_tracking._QUERY_VERDICTS, clear=True)
    return mocker.patch("reporting.services.query_validator.validate_query", AsyncMock(return_value=ValidationResult()))


@pytest.mark.parametrize(
    ("records", "expected"),
    [([[0]], False), ([[2]], True), ([[True]], True), ([[False]], False), ([], None), ([["x"]], None)],
)
async def test_vulnerability_still_open_runs_the_rows_query(mocker, validator, records, expected):
    query = mocker.patch("reporting.services.reporting_neo4j.run_query_with_retry", AsyncMock(return_value=records))

    assert (
        await remediation_tracking.vulnerability_still_open(_row(open_vulnerabilities_cypher=_OPEN_QUERY)) is expected
    )
    assert query.await_args.args == (
        _OPEN_QUERY,
        {"repo": "org/app", "package": "requests", "ecosystem": "pip"},
    )
    validator.assert_awaited_once_with(_OPEN_QUERY)


async def test_vulnerability_still_open_is_unknown_without_a_query_or_when_failing(mocker, validator):
    query = mocker.patch(
        "reporting.services.reporting_neo4j.run_query_with_retry", AsyncMock(side_effect=RuntimeError("down"))
    )
    assert await remediation_tracking.vulnerability_still_open(_row(open_vulnerabilities_cypher=_OPEN_QUERY)) is None

    query.reset_mock()
    assert await remediation_tracking.vulnerability_still_open(_row(open_vulnerabilities_cypher="  ")) is None
    query.assert_not_awaited()


async def test_vulnerability_still_open_never_runs_a_query_that_fails_validation(mocker, validator):
    from reporting.services.query_validator import ValidationResult

    validator.return_value = ValidationResult(errors=["query writes to the graph"])
    query = mocker.patch("reporting.services.reporting_neo4j.run_query_with_retry", AsyncMock(return_value=[[0]]))
    row = _row(open_vulnerabilities_cypher="MATCH (n) DETACH DELETE n RETURN 0")

    assert await remediation_tracking.vulnerability_still_open(row) is None
    assert await remediation_tracking.vulnerability_still_open(row) is None
    query.assert_not_awaited()
    validator.assert_awaited_once()  # the verdict is reused


async def test_record_pull_request_stores_the_runs_query_and_a_later_run_replaces_it(github):
    first = await _record_from_github(9, ["CVE-2"], open_vulnerabilities_cypher="RETURN 1")
    assert first.open_vulnerabilities_cypher == "RETURN 1"

    again = await _record_from_github(9, ["CVE-2"], event="adopted", open_vulnerabilities_cypher="")
    assert again.open_vulnerabilities_cypher == ""


# --- forks -------------------------------------------------------------------------


@pytest.fixture
def fork_api(mocker):
    repos: dict[str, dict[str, Any]] = {}

    async def get_repository(name: str) -> dict[str, Any] | None:
        return repos.get(name.lower())

    created: list[tuple[str, str]] = []

    async def create_fork(repo: str, *, org: str = "") -> dict[str, Any]:
        name = f"{org or 'bot'}/app-{len(created) + 1}"
        created.append((repo, org))
        repos[name] = {"full_name": name, "id": 100 + len(created), "fork": True, "parent": {"full_name": repo}}
        return repos[name]

    mocker.patch("reporting.services.github_checks.token_login", AsyncMock(return_value="bot"))
    mocker.patch("reporting.services.github_checks.get_repository", side_effect=get_repository)
    mocker.patch("reporting.services.github_checks.create_fork", side_effect=create_fork)
    mocker.patch("reporting.services.github_checks.wait_for_fork_ready", AsyncMock())
    return type("ForkAPI", (), {"repos": repos, "created": created})


async def test_ensure_fork_creates_once_then_reuses_the_recorded_fork(fork_api):
    first = await remediation_tracking.ensure_fork("org/app", org="forks")
    second = await remediation_tracking.ensure_fork("org/app", org="forks")

    assert first == second == "forks/app-1"
    assert fork_api.created == [("org/app", "forks")]
    recorded = await report_store.get_remediation_fork("github.com", "org/app", "forks")
    assert recorded.fork_full_name == "forks/app-1"


async def test_ensure_fork_adopts_an_existing_conventionally_named_fork(fork_api):
    fork_api.repos["forks/app"] = {"full_name": "forks/app", "id": 5, "fork": True, "parent": {"full_name": "org/app"}}

    assert await remediation_tracking.ensure_fork("org/app", org="forks") == "forks/app"
    assert fork_api.created == []


async def test_ensure_fork_does_not_adopt_an_unrelated_repository(fork_api):
    fork_api.repos["forks/app"] = {"full_name": "forks/app", "fork": False}

    assert await remediation_tracking.ensure_fork("org/app", org="forks") == "forks/app-1"


async def test_ensure_fork_replaces_a_recorded_fork_that_is_gone(fork_api):
    await report_store.put_remediation_fork(
        RemediationFork(
            github_host="github.com",
            repo="org/app",
            fork_owner="bot",
            fork_full_name="bot/deleted",
            created_at=_NOW,
            verified_at=_NOW,
        )
    )

    assert await remediation_tracking.ensure_fork("org/app") == "bot/app-1"
    recorded = await report_store.get_remediation_fork("github.com", "org/app", "bot")
    assert recorded.fork_full_name == "bot/app-1"


async def test_ensure_fork_follows_a_renamed_fork(fork_api):
    await report_store.put_remediation_fork(
        RemediationFork(
            github_host="github.com",
            repo="org/app",
            fork_owner="bot",
            fork_full_name="bot/old-name",
            created_at=_NOW,
            verified_at=_NOW,
        )
    )
    # GitHub redirects the old name to the renamed repository.
    fork_api.repos["bot/old-name"] = {
        "full_name": "bot/new-name",
        "id": 7,
        "fork": True,
        "parent": {"full_name": "org/app"},
    }

    assert await remediation_tracking.ensure_fork("org/app") == "bot/new-name"
    assert fork_api.created == []
    recorded = await report_store.get_remediation_fork("github.com", "org/app", "bot")
    assert recorded.fork_full_name == "bot/new-name"
    assert recorded.created_at == _NOW


async def test_record_rebase_counts_only_conflict_fixes_and_survives_re_recording(github):
    first = await _record_from_github(9, ["CVE-2"])

    clean = await report_store.record_remediation_rebase(first.remediation_id, "base1", conflict=False)
    assert clean is not None
    assert (clean.rebased_onto_sha, clean.conflict_fix_attempts) == ("base1", 0)
    conflict = await report_store.record_remediation_rebase(first.remediation_id, "base2", conflict=True)
    assert conflict is not None
    assert (conflict.rebased_onto_sha, conflict.conflict_fix_attempts) == ("base2", 1)

    again = await _record_from_github(9, ["CVE-2"], event="adopted")
    assert (again.rebased_onto_sha, again.conflict_fix_attempts) == ("base2", 1)
    assert await report_store.record_remediation_rebase("missing", "base3", conflict=True) is None


async def test_the_settled_base_and_the_end_of_the_runs_watch_survive_re_recording(github):
    first = await _record_from_github(9, ["CVE-2"])
    assert (first.base_sha_seen, first.run_watch_ended_at) == ("", None)

    await report_store.update_remediation_pull_request(
        first.remediation_id, {"base_sha_seen": "base1", "run_watch_ended_at": _NOW}
    )

    again = await _record_from_github(9, ["CVE-2"], event="adopted")
    assert (again.base_sha_seen, again.run_watch_ended_at) == ("base1", _NOW)
