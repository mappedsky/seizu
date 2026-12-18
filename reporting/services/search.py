"""Search across every kind of record, limited to the kinds the caller may read.

Each kind is searched only with the permission its own list route requires,
and a result names its parent only if that parent's permission is held too,
so search can never show a name its page would not (STO-020).
"""

from collections.abc import Iterable

from reporting import settings
from reporting.authnz import CurrentUser
from reporting.authnz.permissions import Permission
from reporting.schema.search import (
    ResourceKind,
    ResourceSearchResult,
    SearchResponse,
    SearchSection,
    SearchSuggestion,
    SuggestionKind,
    SuggestResponse,
)
from reporting.services import report_store

#: The permission each kind is read with: the one its list route requires.
KIND_PERMISSIONS: dict[SuggestionKind, Permission] = {
    "report": Permission.REPORTS_READ,
    "space": Permission.SPACES_READ,
    "subspace": Permission.SPACES_READ,
    "workflow": Permission.WORKFLOWS_READ,
    "toolset": Permission.TOOLSETS_READ,
    "tool": Permission.TOOLS_READ,
    "plugin": Permission.PLUGINS_READ,
    "skill": Permission.PLUGINS_READ,
    "scheduled_chat": Permission.CHAT_SCHEDULE,
}

#: The kind each kind's parent is, whose permission reading its name needs.
PARENT_KINDS: dict[SuggestionKind, SuggestionKind] = {
    "subspace": "space",
    "tool": "toolset",
    "skill": "plugin",
}

SECTION_KINDS: dict[SearchSection, tuple[SuggestionKind, ...]] = {
    "reports": ("report",),
    "spaces": ("space", "subspace"),
    "workflows": ("workflow",),
    "toolsets": ("toolset", "tool"),
    "plugins": ("plugin", "skill"),
    "scheduled_chats": ("scheduled_chat",),
}


def readable_kinds(current: CurrentUser) -> list[SuggestionKind]:
    """The kinds ``current`` may read, in the order the search page lists them."""
    kinds: list[SuggestionKind] = []
    for section_kinds in SECTION_KINDS.values():
        for kind in section_kinds:
            if kind == "scheduled_chat" and not (settings.CHAT_ENABLED and settings.CHAT_SCHEDULES_ENABLED):
                continue
            if KIND_PERMISSIONS[kind].value in current.permissions:
                kinds.append(kind)
    return kinds


def _hide_unreadable_parents(items: Iterable[ResourceSearchResult | SearchSuggestion], current: CurrentUser) -> None:
    """Blank the parent name of each item whose parent ``current`` may not read; its id still navigates."""
    for item in items:
        parent = PARENT_KINDS.get(item.kind)
        if parent is not None and KIND_PERMISSIONS[parent].value not in current.permissions:
            item.parent_name = None


def _sections(kinds: list[SuggestionKind]) -> list[SearchSection]:
    return [section for section, section_kinds in SECTION_KINDS.items() if any(k in kinds for k in section_kinds)]


async def search(query: str, current: CurrentUser, limit: int) -> SearchResponse:
    """Up to ``limit`` results in each section ``current`` may read.

    Raises ``SearchError`` when the database cannot answer it in time.
    """
    kinds = readable_kinds(current)
    user_id = current.user.user_id
    truncated: list[SearchSection] = []
    reports = []
    if "report" in kinds:
        # One more than shown, to tell whether there are more.
        reports = await report_store.search_reports(query, user_id, limit=limit + 1)
        if len(reports) > limit:
            truncated.append("reports")
            reports = reports[:limit]
    resource_kinds: list[ResourceKind] = [k for k in kinds if k != "report"]
    found = await report_store.search_resources(query, user_id, resource_kinds, limit=limit + 1)
    _hide_unreadable_parents(found, current)
    resources = []
    for section in _sections(kinds):
        if section == "reports":
            continue
        in_section = sorted((r for r in found if r.section == section), key=lambda r: -r.score)
        if len(in_section) > limit:
            truncated.append(section)
        resources.extend(in_section[:limit])
    return SearchResponse(
        query=query,
        sections=_sections(kinds),
        reports=reports,
        resources=resources,
        truncated=truncated,
    )


async def suggest(query: str, current: CurrentUser, limit: int) -> SuggestResponse:
    """Records ``current`` may read whose names contain every word typed so far."""
    suggestions = await report_store.suggest(query, current.user.user_id, readable_kinds(current), limit=limit)
    _hide_unreadable_parents(suggestions, current)
    return SuggestResponse(query=query, suggestions=suggestions)
