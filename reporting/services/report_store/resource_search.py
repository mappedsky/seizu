"""Search over the records other than reports, and name suggestions over all of them.

Resources are searched by name and description at query time rather than from
an index: there are few of them, and every row is read with the same
web-search syntax and prefix matching as reports (STO-020).
"""

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Float, func, literal_column, null
from sqlalchemy import select as sa_select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel, col

from reporting.schema.search import (
    ResourceKind,
    ResourceSearchResult,
    SearchSection,
    SearchSegment,
    SearchSuggestion,
    SearchTimeoutError,
    SuggestionKind,
)
from reporting.services.report_store.sql import (
    _SEARCH_TIMEOUT_MESSAGE,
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
    _search_timed_out,
    _snippet_segments,
    _start_search,
)

#: setweight() takes a "char", which a bound parameter is not; names outrank descriptions.
_WEIGHT_NAME: ColumnElement[Any] = literal_column("'A'")
_WEIGHT_TEXT: ColumnElement[Any] = literal_column("'B'")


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
    #: Kinds without their own timestamps show their parent's.
    updated_on_parent: bool = False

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
    return [
        source.column(source.id_col).label("id"),
        source.column(source.name_col).label("name"),
        (source.column(source.parent_fk) if source.parent_fk else null()).label("parent_id"),
        (source.parent_column("name") if source.parent is not None else null()).label("parent_name"),
        (source.column(source.enabled_col) if source.enabled_col else null()).label("enabled"),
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
    config = _search_config()
    tsquery = _prefix_tsquery(config, query)
    if not await _start_search(session, tsquery):
        return []
    results: list[ResourceSearchResult] = []
    try:
        for kind in kinds:
            source = SOURCES[kind]
            name = source.column(source.name_col)
            vector: ColumnElement[Any] = func.setweight(func.to_tsvector(config, name), _WEIGHT_NAME)
            text_value = func.coalesce(source.column(source.text_col), "") if source.text_col else None
            if text_value is not None:
                vector = vector.op("||")(func.setweight(func.to_tsvector(config, text_value), _WEIGHT_TEXT))
            rank = func.ts_rank(vector, tsquery).cast(Float)
            stmt = (
                _base_select(
                    source,
                    user_id,
                    *_row_columns(source),
                    func.ts_headline(config, name, tsquery, _SEARCH_WHOLE_OPTIONS).label("marked_name"),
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
    except DBAPIError as exc:
        if _search_timed_out(exc):
            raise SearchTimeoutError(_SEARCH_TIMEOUT_MESSAGE) from exc
        raise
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
    """``value`` as runs of text, marking each case-insensitive occurrence of any of ``terms``."""
    spans: list[tuple[int, int]] = []
    lowered = value.lower()
    for term in {t.lower() for t in terms if t}:
        spans.extend((m.start(), m.end()) for m in re.finditer(re.escape(term), lowered))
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


def _like_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _suggestion_rank(name: str, query: str, first_term: str) -> tuple[int, int, str]:
    lowered = name.lower()
    if lowered.startswith(query):
        tier = 0
    elif any(word.startswith(first_term) for word in re.split(r"[\W_]+", lowered)):
        tier = 1
    else:
        tier = 2
    return (tier, len(name), lowered)


async def suggest(
    session: AsyncSession,
    query: str,
    user_id: str | None,
    kinds: Collection[SuggestionKind],
    limit: int,
) -> list[SearchSuggestion]:
    """Records of ``kinds`` whose names contain every word of ``query``, best first.

    A name starting with what was typed comes first, then one with a word
    starting with it, then any other; shorter names first within each.
    """
    lowered = " ".join(query.lower().split())
    terms = lowered.split()
    if not terms:
        return []
    found: list[tuple[tuple[int, int, str], SearchSuggestion]] = []
    for kind in kinds:
        stmt: Any
        if kind == "report":
            name = col(ReportRecord.name)
            stmt = sa_select(
                col(ReportRecord.report_id).label("id"),
                name.label("name"),
                null().label("parent_id"),
                null().label("parent_name"),
            ).where(_report_visible_clause(user_id))
        else:
            source = SOURCES[kind]
            name = source.column(source.name_col)
            stmt = _base_select(source, user_id, *_row_columns(source)[:4])
        for term in terms:
            stmt = stmt.where(func.lower(name).like(_like_pattern(term), escape="\\"))
        stmt = stmt.order_by(func.length(name), name).limit(limit)
        for row in (await session.execute(stmt)).all():
            suggestion = SearchSuggestion(
                kind=kind,
                id=row.id,
                name=row.name,
                name_segments=mark_terms(row.name, terms),
                parent_id=row.parent_id,
                parent_name=row.parent_name,
            )
            found.append((_suggestion_rank(row.name, lowered, terms[0]), suggestion))
    found.sort(key=lambda item: item[0])
    return [suggestion for _, suggestion in found[:limit]]
