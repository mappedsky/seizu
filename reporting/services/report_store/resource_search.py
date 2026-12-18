"""Search over the records other than reports, and name suggestions over all of them.

Resources are searched by name and description, each cut to a bound, through
a stored, indexed vector on each table, with the same web-search syntax and
prefix matching as reports (STO-020). Suggestions are one statement over every kind,
ranked in SQL before any limit (STO-021).
"""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Float, String, and_, case, func, literal, literal_column, null, text, union_all
from sqlalchemy import select as sa_select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel, col

from reporting import settings
from reporting.schema.search import (
    ResourceKind,
    ResourceSearchResult,
    SearchSection,
    SearchSegment,
    SearchSuggestion,
    SuggestionKind,
)
from reporting.services.report_store.search_indexes import NAME_CHARS, TEXT_CHARS
from reporting.services.report_store.sql import (
    _SEARCH_WHOLE_OPTIONS,
    _SNIPPET_WHOLE_CHARS,
    PluginRecord,
    PluginSkillRecord,
    ReportRecord,
    ScheduledChatRecord,
    ScheduledQueryRecord,
    SpaceRecord,
    SubspaceRecord,
    ToolRecord,
    ToolsetRecord,
    _marked_snippet,
    _prefix_tsquery,
    _report_visible_clause,
    _search_config,
    _search_failure,
    _snippet_segments,
    _start_search,
)


@dataclass(frozen=True)
class _Source:
    """Where one kind of resource lives, and which of its columns search reads."""

    kind: ResourceKind
    section: SearchSection
    model: type[SQLModel]
    id_col: str
    name_col: str
    text_col: str | None = None
    #: The record it belongs to, the column naming it, and that record's key.
    parent: type[SQLModel] | None = None
    parent_fk: str | None = None
    parent_pk: str | None = None
    #: Only rows whose column holds the caller's user id are theirs to find.
    owner_col: str | None = None
    enabled_col: str | None = "enabled"
    #: Enabled only while its parent is too, as its own page shows it.
    parent_enabled: bool = False
    #: Kinds without their own timestamps show their parent's.
    updated_on_parent: bool = False

    @property
    def table(self) -> str:
        return str(self.model.__tablename__)

    def column(self, name: str) -> Any:
        return getattr(self.model, name)

    def parent_column(self, name: str) -> Any:
        assert self.parent is not None
        return getattr(self.parent, name)


SOURCES: dict[ResourceKind, _Source] = {
    source.kind: source
    for source in (
        _Source("space", "spaces", SpaceRecord, "space_id", "name", "description", enabled_col=None),
        _Source(
            "subspace",
            "spaces",
            SubspaceRecord,
            "subspace_id",
            "name",
            parent=SpaceRecord,
            parent_fk="space_id",
            parent_pk="space_id",
            enabled_col=None,
        ),
        _Source("workflow", "workflows", ScheduledQueryRecord, "scheduled_query_id", "name"),
        _Source("toolset", "toolsets", ToolsetRecord, "toolset_id", "name", "description"),
        _Source(
            "tool",
            "toolsets",
            ToolRecord,
            "tool_id",
            "name",
            "description",
            parent=ToolsetRecord,
            parent_fk="toolset_id",
            parent_pk="toolset_id",
            parent_enabled=True,
        ),
        _Source("plugin", "plugins", PluginRecord, "plugin_id", "name", "description"),
        _Source(
            "skill",
            "plugins",
            PluginSkillRecord,
            "skill_id",
            "title",
            "description",
            parent=PluginRecord,
            parent_fk="plugin_id",
            parent_pk="plugin_id",
            updated_on_parent=True,
        ),
        _Source(
            "scheduled_chat",
            "scheduled_chats",
            ScheduledChatRecord,
            "scheduled_chat_id",
            "name",
            "prompt",
            owner_col="created_by",
        ),
    )
}


def _base_select(source: _Source, user_id: str | None, *columns: Any) -> Any:
    """``columns`` from the source's rows the caller may find, joined to their parents."""
    stmt = sa_select(*columns).select_from(source.model)
    if source.parent is not None:
        assert source.parent_fk is not None and source.parent_pk is not None
        stmt = stmt.outerjoin(source.parent, source.parent_column(source.parent_pk) == source.column(source.parent_fk))
    if source.owner_col is not None and user_id is not None:
        stmt = stmt.where(source.column(source.owner_col) == user_id)
    return stmt


def _row_columns(source: _Source) -> list[Any]:
    """id, name, parent id, parent name, enabled, updated_at, updated_by: the shape every query returns first."""
    stamped = source.parent_column if source.updated_on_parent else source.column
    enabled: Any = null()
    if source.enabled_col:
        enabled = source.column(source.enabled_col)
        if source.parent_enabled:
            enabled = and_(enabled, source.parent_column(source.enabled_col))
    return [
        source.column(source.id_col).label("id"),
        source.column(source.name_col).label("name"),
        (source.column(source.parent_fk) if source.parent_fk else null()).label("parent_id"),
        (source.parent_column("name") if source.parent is not None else null()).label("parent_name"),
        enabled.label("enabled"),
        stamped("updated_at").label("updated_at"),
        stamped("updated_by").label("updated_by"),
    ]


async def search_resources(
    session: AsyncSession,
    query: str,
    user_id: str | None,
    kinds: Collection[ResourceKind],
    limit: int,
    postgres: bool,
) -> list[ResourceSearchResult]:
    """Up to ``limit`` matches of each kind, best first within each kind."""
    if not kinds:
        return []
    if not postgres:
        return await _search_fallback(session, query, user_id, kinds, limit)
    try:
        return await _search_postgres(session, query, user_id, kinds, limit)
    except DBAPIError as exc:
        failure = _search_failure(exc)
    raise failure


async def _search_postgres(
    session: AsyncSession,
    query: str,
    user_id: str | None,
    kinds: Collection[ResourceKind],
    limit: int,
) -> list[ResourceSearchResult]:
    config = _search_config()
    tsquery = _prefix_tsquery(config, query)
    if not await _start_search(session, tsquery):
        return []
    results: list[ResourceSearchResult] = []
    for kind in kinds:
        source = SOURCES[kind]
        table = source.table
        name = source.column(source.name_col)
        # Stored and kept by a trigger (migration 0022): name weighted A,
        # description B, each cut to a bound. Ranked as stored, never rebuilt
        # per row.
        vector: ColumnElement[Any] = literal_column(f"{table}.search_vector")
        text_value = (
            func.left(func.coalesce(source.column(source.text_col), ""), TEXT_CHARS) if source.text_col else None
        )
        rank = func.ts_rank(vector, tsquery).cast(Float)
        stmt = (
            _base_select(
                source,
                user_id,
                *_row_columns(source),
                func.ts_headline(config, func.left(name, NAME_CHARS), tsquery, _SEARCH_WHOLE_OPTIONS).label(
                    "marked_name"
                ),
                (_marked_snippet(config, text_value, tsquery) if text_value is not None else null()).label(
                    "marked_text"
                ),
                rank.label("rank"),
            )
            .where(vector.op("@@")(tsquery))
            .order_by(rank.desc(), name)
            .limit(limit)
        )
        for row in (await session.execute(stmt)).all():
            results.append(_result(source, row, row.marked_name, row.marked_text, float(row.rank)))
    return results


def _result(source: _Source, row: Any, marked_name: str, marked_text: str | None, score: float) -> ResourceSearchResult:
    name, name_segments = _snippet_segments(marked_name or row.name)
    snippet, segments = _snippet_segments(marked_text) if marked_text else (None, [])
    return ResourceSearchResult(
        kind=source.kind,
        section=source.section,
        id=row.id,
        name=name,
        name_segments=name_segments,
        parent_id=row.parent_id,
        parent_name=row.parent_name,
        snippet=snippet or None,
        segments=segments if snippet else [],
        enabled=row.enabled,
        updated_at=row.updated_at or "",
        updated_by=row.updated_by,
        score=score,
    )


def mark_terms(value: str, terms: Collection[str]) -> list[SearchSegment]:
    """``value`` as runs of text, marking each case-insensitive occurrence of any of ``terms``.

    Matched against ``value`` itself, not a lowercased copy: lowercasing can
    change a string's length, and the spans would then fall on other text.
    """
    spans: list[tuple[int, int]] = []
    for term in {t.lower() for t in terms if t}:
        spans.extend((m.start(), m.end()) for m in re.finditer(re.escape(term), value, re.IGNORECASE))
    segments: list[SearchSegment] = []
    position = 0
    for start, end in sorted(spans):
        if end <= position:
            continue
        start = max(start, position)
        if start > position:
            segments.append(SearchSegment(text=value[position:start]))
        if segments and segments[-1].matched:
            segments[-1] = SearchSegment(text=segments[-1].text + value[start:end], matched=True)
        else:
            segments.append(SearchSegment(text=value[start:end], matched=True))
        position = end
    if position < len(value):
        segments.append(SearchSegment(text=value[position:]))
    return segments


async def _search_fallback(
    session: AsyncSession,
    query: str,
    user_id: str | None,
    kinds: Collection[ResourceKind],
    limit: int,
) -> list[ResourceSearchResult]:
    """Case-insensitive all-terms match, for the SQLite engines unit tests use.

    Not a ranking anyone should rely on: production is PostgreSQL only.
    """
    terms = [t for t in re.findall(r"\w+", query.lower()) if t]
    if not terms:
        return []
    results: list[ResourceSearchResult] = []
    for kind in kinds:
        source = SOURCES[kind]
        text_column = source.column(source.text_col).label("text") if source.text_col else null().label("text")
        stmt = _base_select(source, user_id, *_row_columns(source), text_column)
        found: list[ResourceSearchResult] = []
        for row in (await session.execute(stmt)).all():
            name = (row.name or "").lower()
            text = row.text or ""
            if not all(term in f"{name} {text.lower()}" for term in terms):
                continue
            result = _result(source, row, row.name, None, 1.0 if all(term in name for term in terms) else 0.5)
            result.name_segments = mark_terms(row.name, terms)
            if text:
                result.snippet = text[:_SNIPPET_WHOLE_CHARS]
                result.segments = mark_terms(result.snippet, terms)
            found.append(result)
        found.sort(key=lambda r: (-r.score, r.name.lower()))
        results.extend(found[:limit])
    return results


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


#: Characters that start a new word in a name, for ranking suggestions.
_WORD_SEPARATORS = "-_./:,;()[]{}|@#"
_SEPARATOR_SPACES = str.maketrans(_WORD_SEPARATORS, " " * len(_WORD_SEPARATORS))
#: A suggestion needs a term with this many letters or digits in a row: the
#: fewest a trigram index can look up. Shorter text would match most names.
SUGGEST_MIN_RUN = 3
_USABLE_TERM = re.compile(rf"[^\W_]{{{SUGGEST_MIN_RUN}}}")


def suggestible(query: str) -> bool:
    """Whether ``query`` has a term long enough to look up by index."""
    return any(_USABLE_TERM.search(term) for term in query.lower().split())


def _suggestion_select(
    kind: SuggestionKind, user_id: str | None, terms: list[str], prefix: str, word_start: str, limit: int
) -> Any:
    """One kind's best ``limit`` suggestions, with the columns every kind's share: ranked as the whole list is."""
    stmt: Any
    if kind == "report":
        name = col(ReportRecord.name)
        stmt = sa_select(
            col(ReportRecord.report_id).label("id"),
            name.label("name"),
            null().cast(String).label("parent_id"),
            null().cast(String).label("parent_name"),
        ).where(_report_visible_clause(user_id))
    else:
        source = SOURCES[kind]
        name = source.column(source.name_col)
        stmt = _base_select(source, user_id, *_row_columns(source)[:4])
    lowered = func.lower(name)
    for term in terms:
        stmt = stmt.where(lowered.like(f"%{_escape_like(term)}%", escape="\\"))
    spaced: Any = lowered
    for separator in _WORD_SEPARATORS:
        spaced = func.replace(spaced, separator, " ")
    tier = case(
        (lowered.like(f"{_escape_like(prefix)}%", escape="\\"), 0),
        (literal(" ", String).concat(spaced).like(f"% {_escape_like(word_start)}%", escape="\\"), 1),
        else_=2,
    )
    stmt = stmt.add_columns(
        literal(kind, String).label("kind"),
        tier.label("tier"),
        func.length(name).label("name_length"),
        lowered.label("sort_name"),
    )
    ranked = stmt.subquery()
    return sa_select(ranked).order_by(*_suggestion_order(ranked)).limit(limit)


def _suggestion_order(rows: Any) -> list[Any]:
    """A name starting with the text, then one with a word starting with it, then any; shorter first."""
    return [rows.c.tier, rows.c.name_length, rows.c.sort_name, rows.c.name, rows.c.kind, rows.c.id]


async def suggest(
    session: AsyncSession,
    query: str,
    user_id: str | None,
    kinds: Collection[SuggestionKind],
    limit: int,
) -> list[SearchSuggestion]:
    """Records of ``kinds`` whose names contain every word of ``query``, best first.

    One statement: each kind's best ``limit``, ranked in SQL by the same key
    as the merged list, so no better match is dropped before ranking. Bounded
    by ``SEARCH_SUGGEST_TIMEOUT_SECONDS`` on PostgreSQL. Nothing for text
    :func:`suggestible` refuses.
    """
    lowered = " ".join(query.lower().split())
    terms = lowered.split()
    if not terms or not kinds or not suggestible(lowered):
        return []
    word_start = " ".join(terms[0].translate(_SEPARATOR_SPACES).split())
    branches = [
        sa_select(_suggestion_select(kind, user_id, terms, lowered, word_start, limit).subquery()) for kind in kinds
    ]
    merged = union_all(*branches).subquery()
    stmt = sa_select(merged).order_by(*_suggestion_order(merged)).limit(limit)
    try:
        rows = await _suggestion_rows(session, stmt)
    except DBAPIError as exc:
        failure = _search_failure(exc)
    else:
        return _suggestions(rows, terms)
    raise failure


async def _suggestion_rows(session: AsyncSession, stmt: Any) -> Sequence[Any]:
    if session.get_bind().dialect.name == "postgresql":
        timeout_ms = max(0, int(settings.SEARCH_SUGGEST_TIMEOUT_SECONDS * 1000))
        if timeout_ms:
            # SET takes no bind parameters; the value is an int from settings.
            await session.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
    return (await session.execute(stmt)).all()


def _suggestions(rows: Sequence[Any], terms: list[str]) -> list[SearchSuggestion]:
    return [
        SearchSuggestion(
            kind=row.kind,
            id=row.id,
            name=row.name,
            name_segments=mark_terms(row.name, terms),
            parent_id=row.parent_id,
            parent_name=row.parent_name,
        )
        for row in rows
    ]
