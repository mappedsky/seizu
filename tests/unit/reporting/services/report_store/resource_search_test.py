"""Search and suggestions over records other than reports: what is found, for whom, and how marked.

These run on SQLite, which uses the store's simple fallback matcher; access
rules (owners, report visibility) are the same SQL on PostgreSQL.
"""

from unittest.mock import patch

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel

from reporting import settings
from reporting.schema.search import SearchTimeoutError, SearchUnavailableError
from reporting.services.report_store import resource_search
from reporting.services.report_store import sql as sql_module
from reporting.services.report_store.resource_search import SOURCES, mark_terms
from reporting.services.report_store.sql import (
    PluginRecord,
    PluginSkillRecord,
    ReportRecord,
    ScheduledChatRecord,
    ScheduledQueryRecord,
    SpaceRecord,
    SQLModelReportStore,
    SubspaceRecord,
    ToolRecord,
    ToolsetRecord,
)

_NOW = "2026-01-01T00:00:00+00:00"
_STAMP = {"created_at": _NOW, "updated_at": _NOW, "created_by": "u1", "updated_by": "u1"}
ALL_KINDS = list(SOURCES)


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
    async with AsyncSession(engine) as session:
        session.add_all(
            [
                SpaceRecord(space_id="s1", name="Cloud estate", description="Accounts and buckets", **_STAMP),
                SubspaceRecord(subspace_id="ss1", space_id="s1", name="Storage buckets", **_STAMP),
                ScheduledQueryRecord(
                    scheduled_query_id="w1", name="Bucket exposure alert", cypher="RETURN 1", **_STAMP
                ),
                # Shorter, but "sec" starts the other's name: it must not crowd it out.
                ScheduledQueryRecord(scheduled_query_id="w2", name="x sec", cypher="RETURN 1", **_STAMP),
                ScheduledQueryRecord(scheduled_query_id="w3", name="Security inventory", cypher="RETURN 1", **_STAMP),
                ToolsetRecord(toolset_id="t1", name="CVE Analysis", description="Vulnerability tools", **_STAMP),
                ToolRecord(
                    tool_id="tool1",
                    toolset_id="t1",
                    name="get_cve",
                    description="Details of one CVE",
                    cypher="RETURN 1",
                    enabled=False,
                    **_STAMP,
                ),
                PluginRecord(plugin_id="p1", name="cve-response", description="Respond to vulnerabilities", **_STAMP),
                PluginSkillRecord(
                    plugin_id="p1",
                    skill_id="k1",
                    portable_name="triage",
                    title="CVE triage",
                    description="Rank open findings",
                    template="",
                    source_path="skills/triage/SKILL.md",
                    revision=1,
                    package_digest="d",
                ),
                ScheduledChatRecord(
                    scheduled_chat_id="c1",
                    name="Weekly bucket review",
                    prompt="Summarise public buckets",
                    **_STAMP,
                ),
                ScheduledChatRecord(
                    scheduled_chat_id="c2",
                    name="Another user's bucket chat",
                    prompt="Their buckets",
                    **{**_STAMP, "created_by": "u2"},
                ),
                ReportRecord(report_id="r1", name="Bucket inventory", access={"scope": "public"}, **_STAMP),
                ReportRecord(
                    report_id="r2", name="Bucket draft", access={"scope": "private"}, **{**_STAMP, "created_by": "u2"}
                ),
                ReportRecord(report_id="r3", name="100% coverage_report", access={"scope": "public"}, **_STAMP),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


@pytest.fixture()
def store(engine):
    with patch("reporting.services.report_store.sql._get_engine", return_value=engine):
        yield SQLModelReportStore()


def _marked(segments) -> str:
    return "".join(f"[{s.text}]" if s.matched else s.text for s in segments)


async def test_each_kind_is_found_by_name_or_description(store):
    found = {(r.kind, r.id) for r in await store.search_resources("bucket", "u1", ALL_KINDS)}
    assert found == {
        ("space", "s1"),  # by description
        ("subspace", "ss1"),
        ("workflow", "w1"),
        ("scheduled_chat", "c1"),
    }
    found = {(r.kind, r.id) for r in await store.search_resources("cve", "u1", ALL_KINDS)}
    assert found == {("toolset", "t1"), ("tool", "tool1"), ("plugin", "p1"), ("skill", "k1")}


async def test_results_carry_their_parent_section_and_marks(store):
    by_id = {r.id: r for r in await store.search_resources("cve", "u1", ALL_KINDS)}
    tool = by_id["tool1"]
    assert (tool.section, tool.parent_id, tool.parent_name) == ("toolsets", "t1", "CVE Analysis")
    assert tool.enabled is False
    assert _marked(tool.name_segments) == "get_[cve]"
    assert tool.snippet == "Details of one CVE"
    assert _marked(tool.segments) == "Details of one [CVE]"
    skill = by_id["k1"]
    assert (skill.section, skill.parent_name, skill.name) == ("plugins", "cve-response", "CVE triage")
    # A skill has no timestamps of its own; it shows its plugin's.
    assert skill.updated_at == _NOW
    bucket = {r.id: r for r in await store.search_resources("bucket", "u1", ["space", "subspace"])}
    assert bucket["ss1"].score > bucket["s1"].score  # a name match outranks a description-only one


async def test_scheduled_chats_are_found_only_by_their_owner(store):
    assert {r.id for r in await store.search_resources("bucket", "u1", ["scheduled_chat"])} == {"c1"}
    assert {r.id for r in await store.search_resources("bucket", "u2", ["scheduled_chat"])} == {"c2"}


async def test_only_the_kinds_asked_for_are_searched(store):
    assert {r.kind for r in await store.search_resources("bucket", "u1", ["workflow"])} == {"workflow"}
    assert await store.search_resources("bucket", "u1", []) == []


async def test_limit_applies_to_each_kind(store):
    results = await store.search_resources("bucket", "u1", ["space", "subspace", "workflow"], limit=1)
    assert sorted(r.kind for r in results) == ["space", "subspace", "workflow"]


async def test_suggestions_rank_names_that_start_with_the_text_first(store):
    suggestions = await store.suggest("bucket", "u1", ["report", *ALL_KINDS], limit=10)
    names = [s.name for s in suggestions]
    # Names starting with the text, shortest first, then names with a word starting with it.
    assert names[:2] == ["Bucket inventory", "Bucket exposure alert"]
    assert names[2:] == ["Storage buckets", "Weekly bucket review"]
    assert _marked(suggestions[2].name_segments) == "Storage [bucket]s"
    assert suggestions[2].parent_name == "Cloud estate"


async def test_suggestions_apply_the_same_access_as_search(store):
    kinds = ["report", "scheduled_chat"]
    assert {s.id for s in await store.suggest("bucket", "u1", kinds)} == {"r1", "c1"}
    assert {s.id for s in await store.suggest("bucket", "u2", kinds)} == {"r1", "r2", "c2"}
    assert {s.id for s in await store.suggest("bucket", "u1", ["workflow"])} == {"w1"}


async def test_suggestions_need_every_word_and_take_wildcards_literally(store):
    assert [s.id for s in await store.suggest("cve tri", "u1", ALL_KINDS)] == ["k1"]
    assert [s.id for s in await store.suggest("100%", "u1", ["report"])] == ["r3"]
    assert [s.id for s in await store.suggest("coverage_r", "u1", ["report"])] == ["r3"]
    # As LIKE wildcards these would match "Bucket inventory" and "100% coverage".
    assert await store.suggest("bucket_inv", "u1", ["report"]) == []
    assert await store.suggest("100%c", "u1", ["report"]) == []
    assert await store.suggest("   ", "u1", ["report"]) == []


@pytest.mark.parametrize("query", ["b", "bu", "c v e", "a-b", "__"])
async def test_text_without_three_letters_in_a_row_suggests_nothing(store, query):
    """It would match most names, and no trigram index can look it up (STO-021)."""
    assert await store.suggest(query, "u1", ["report", *ALL_KINDS]) == []


async def test_suggestions_are_ranked_before_any_limit(store):
    """The best match of a kind is not dropped for a shorter, weaker one."""
    assert [s.name for s in await store.suggest("sec", "u1", ["workflow"], limit=1)] == ["Security inventory"]
    assert [s.name for s in await store.suggest("sec", "u1", ALL_KINDS, limit=2)] == ["Security inventory", "x sec"]


async def test_a_tool_of_a_disabled_toolset_is_shown_disabled(engine, store):
    async with AsyncSession(engine) as session:
        tool = await session.get(ToolRecord, "tool1")
        toolset = await session.get(ToolsetRecord, "t1")
        assert tool is not None and toolset is not None
        tool.enabled, toolset.enabled = True, True
        await session.commit()
    assert {r.id: r.enabled for r in await store.search_resources("cve", "u1", ["tool"])} == {"tool1": True}
    async with AsyncSession(engine) as session:
        toolset = await session.get(ToolsetRecord, "t1")
        assert toolset is not None
        toolset.enabled = False
        await session.commit()
    assert {r.id: r.enabled for r in await store.search_resources("cve", "u1", ["tool"])} == {"tool1": False}


def _database_error(sqlstate: str | None = None) -> DBAPIError:
    """An error that quotes the search terms, as PostgreSQL's can."""
    orig = Exception('invalid input: "private words"')
    if sqlstate:
        orig.sqlstate = sqlstate  # type: ignore[attr-defined]
    return DBAPIError("SELECT 1", {"term": "private words"}, orig)


@pytest.mark.parametrize(("sqlstate", "expected"), [(None, SearchUnavailableError), ("57014", SearchTimeoutError)])
@pytest.mark.parametrize("search", ["resources", "suggest", "reports"])
async def test_a_database_failure_becomes_an_error_without_the_terms(engine, store, search, sqlstate, expected, caplog):
    """Nothing the database said, and no bound value, reaches the error, its chain or the log (STO-019)."""
    with patch.object(AsyncSession, "execute", side_effect=_database_error(sqlstate)):
        with pytest.raises(expected) as raised:
            if search == "resources":
                await resource_search.search_resources(
                    AsyncSession(engine), "private words", "u1", ["space"], 5, postgres=True
                )
            elif search == "suggest":
                await store.suggest("private words", "u1", ["report"])
            else:
                await sql_module._search_report_chunks_postgres(AsyncSession(engine), "private words", "u1", 5, 3)
    error = raised.value
    assert "private" not in str(error)
    assert error.__cause__ is None and error.__context__ is None
    assert "private" not in caplog.text


def test_the_engine_never_quotes_bound_values_in_errors(monkeypatch):
    monkeypatch.setattr(settings, "SQL_DATABASE_URL", "postgresql://db.invalid/seizu")
    assert sql_module._get_engine().sync_engine.hide_parameters is True


@pytest.mark.parametrize(
    ("value", "terms", "marked"),
    [
        ("CVE triage", ["cve"], "[CVE] triage"),
        ("abcabc", ["bc"], "a[bc]a[bc]"),
        ("cloud", ["clo", "loud"], "[cloud]"),
        ("nothing", ["x"], "nothing"),
        ("", ["x"], ""),
        # Lowercasing "İ" adds a character; spans must still fall on the original.
        ("İstanbul Review", ["review"], "İstanbul [Review]"),
    ],
)
def test_mark_terms(value, terms, marked):
    assert _marked(mark_terms(value, terms)) == marked
