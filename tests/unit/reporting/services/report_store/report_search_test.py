"""Report search in the SQL store: what is indexed, when, and who can find it.

These run on SQLite, which uses the store's simple fallback matcher; the
PostgreSQL full-text query shares the visibility clause tested here.
"""

from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel, col, delete, select, update

from reporting.schema.report_config import ReportAccess
from reporting.services.report_store import sql as sql_module
from reporting.services.report_store.sql import (
    ReportRecord,
    ReportSearchChunkRecord,
    ReportVersionRecord,
    SQLModelReportStore,
    _report_visible_clause,
    _report_visible_to_user,
)

_PUBLIC = ReportAccess(scope="public")


@pytest.fixture(autouse=True)
def reset_engine():
    original = sql_module._engine
    sql_module._engine = None
    yield
    sql_module._engine = original


@pytest.fixture()
async def engine(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'search.db'}", poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture()
def store(engine):
    with patch("reporting.services.report_store.sql._get_engine", return_value=engine):
        yield SQLModelReportStore()


def _config(markdown: str) -> dict:
    return {"rows": [{"name": "Findings", "panels": [{"type": "markdown", "markdown": markdown}]}]}


async def _ids(store, query: str, user_id: str | None) -> list[str]:
    return [r.report.report_id for r in await store.search_reports(query, user_id)]


async def test_a_saved_version_replaces_what_is_searchable(store):
    report = await store.create_report(name="Exposure", created_by="alice", access=_PUBLIC)
    rid = report.report_id
    await store.save_report_version(rid, _config("Internet-facing load balancers."), created_by="alice")
    assert await _ids(store, "load balancers", "bob") == [rid]

    await store.save_report_version(rid, _config("Open security groups."), created_by="alice")
    assert await _ids(store, "load balancers", "bob") == []
    results = await store.search_reports("security groups", "bob")
    assert [(m.kind, m.heading) for m in results[0].matches] == [("markdown", "Findings")]
    assert results[0].report.name == "Exposure"


async def test_a_new_report_is_found_by_name_and_a_deleted_one_is_gone(store, engine):
    report = await store.create_report(name="Kubernetes exposure", created_by="alice", access=_PUBLIC)
    assert await _ids(store, "kubernetes", "bob") == [report.report_id]
    await store.delete_report(report.report_id)
    assert await _ids(store, "kubernetes", "bob") == []
    async with engine.connect() as conn:
        assert (await conn.execute(select(ReportSearchChunkRecord))).all() == []


async def test_a_draft_is_found_only_by_its_owner(store):
    draft = await store.create_report(name="Draft findings", created_by="alice")
    await store.save_report_version(draft.report_id, _config("Unannounced breach."), created_by="alice")
    assert await _ids(store, "breach", "alice") == [draft.report_id]
    assert await _ids(store, "breach", "bob") == []

    await store.update_report_visibility(draft.report_id, updated_by="alice", access=_PUBLIC)
    assert await _ids(store, "breach", "bob") == [draft.report_id]
    await store.update_report_visibility(draft.report_id, updated_by="alice", access=ReportAccess(scope="private"))
    assert await _ids(store, "breach", "bob") == []


async def test_results_are_limited_to_whole_reports(store):
    for n in range(3):
        report = await store.create_report(name=f"Report {n}", created_by="alice", access=_PUBLIC)
        await store.save_report_version(report.report_id, _config("shared term\n\nshared term again"), created_by="a")
    results = await store.search_reports("shared", "bob", limit=2, matches_per_report=1)
    assert len(results) == 2
    assert all(len(r.matches) == 1 for r in results)


async def test_the_sql_visibility_clause_agrees_with_the_python_rule(store, engine):
    await store.create_report(name="Public", created_by="alice", access=_PUBLIC)
    await store.create_report(name="Alice draft", created_by="alice")
    await store.create_report(name="Bob draft", created_by="bob")
    async with engine.connect() as conn:
        records = [ReportRecord.model_validate(r._mapping) for r in (await conn.execute(select(ReportRecord))).all()]
        for user_id in ("alice", "bob", "carol", None):
            by_sql = set(
                (await conn.execute(select(ReportRecord.report_id).where(_report_visible_clause(user_id)))).scalars()
            )
            by_python = {r.report_id for r in records if _report_visible_to_user(r, user_id)}
            assert by_sql == by_python, user_id


async def test_startup_indexes_reports_with_missing_or_outdated_rows(store, engine):
    current = await store.create_report(name="Current", created_by="alice", access=_PUBLIC)
    missing = await store.create_report(name="Missing rows", created_by="alice", access=_PUBLIC)
    outdated = await store.create_report(name="Outdated rows", created_by="alice", access=_PUBLIC)
    async with engine.begin() as conn:
        await conn.execute(
            delete(ReportSearchChunkRecord).where(col(ReportSearchChunkRecord.report_id) == missing.report_id)
        )
        await conn.execute(
            update(ReportSearchChunkRecord)
            .where(col(ReportSearchChunkRecord.report_id) == outdated.report_id)
            .values(index_version="0", text="stale")
        )

    await store._reindex_report_search()

    assert await _ids(store, "missing", "bob") == [missing.report_id]
    assert await _ids(store, "outdated", "bob") == [outdated.report_id]
    assert await _ids(store, "stale", "bob") == []
    assert await _ids(store, "current", "bob") == [current.report_id]


async def test_a_malformed_legacy_report_does_not_stop_the_startup_index(store, engine):
    """Saves once accepted any dict; a scalar where a list belongs must be skipped, not fatal."""
    legacy = await store.create_report(name="Legacy report", created_by="alice", access=_PUBLIC)
    valid = await store.create_report(name="Valid report", created_by="alice", access=_PUBLIC)
    await store.save_report_version(valid.report_id, _config("Patch the bastion hosts."), created_by="alice")
    async with engine.begin() as conn:
        await conn.execute(delete(ReportSearchChunkRecord))
        await conn.execute(
            update(ReportVersionRecord)
            .where(col(ReportVersionRecord.report_id) == legacy.report_id)
            .values(config={"inputs": 3, "rows": "junk", "queries": ["x"]})
        )

    await store._reindex_report_search()

    assert await _ids(store, "legacy", "bob") == [legacy.report_id]
    assert await _ids(store, "bastion", "bob") == [valid.report_id]


async def test_one_report_failing_to_index_does_not_stop_the_others(store, engine, mocker):
    first = await store.create_report(name="First report", created_by="alice", access=_PUBLIC)
    second = await store.create_report(name="Second report", created_by="alice", access=_PUBLIC)
    original = sql_module._index_report_text

    async def fail_first(session, report_id, name, config):
        if report_id == first.report_id:
            raise RuntimeError("boom")
        await original(session, report_id, name, config)

    async with engine.begin() as conn:
        await conn.execute(delete(ReportSearchChunkRecord))
    mocker.patch.object(sql_module, "_index_report_text", side_effect=fail_first)

    await store._reindex_report_search()

    assert await _ids(store, "second", "bob") == [second.report_id]
    assert await _ids(store, "first", "bob") == []


@pytest.mark.parametrize(
    ("marked", "plain", "runs"),
    [
        ("no match", "no match", [("no match", False)]),
        ("\ue000CVE\ue001s by repo", "CVEs by repo", [("CVE", True), ("s by repo", False)]),
        (
            "a \ue000load\ue001 \ue000balancer\ue001s",
            "a load balancers",
            [("a ", False), ("load", True), (" ", False), ("balancer", True), ("s", False)],
        ),
        ("\ue000x\ue001\ue000y\ue001", "xy", [("xy", True)]),
        ("", "", []),
    ],
)
def test_a_marked_snippet_splits_into_its_text_and_matched_runs(marked, plain, runs):
    text, segments = sql_module._snippet_segments(marked)
    assert text == plain
    assert [(s.text, s.matched) for s in segments] == runs
