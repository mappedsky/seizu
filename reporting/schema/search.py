"""Models for searching Seizu's own records."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from reporting.schema.report_config import ReportListItem

SEARCH_QUERY_MAX_CHARS = 500
SEARCH_LIMIT_MAX = 50


class SearchError(Exception):
    """A search could not be answered. Carries no search terms and chains no database error (STO-019)."""


class SearchTimeoutError(SearchError):
    """The search did not finish within its timeout."""


class SearchUnavailableError(SearchError):
    """The database failed the search for another reason."""


class ReportSearchRequest(BaseModel):
    """One search, validated the same way for the REST API and the MCP tool."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(
        min_length=1,
        max_length=SEARCH_QUERY_MAX_CHARS,
        description="Words to find. Quoted phrases, OR, and -word to exclude a word are supported.",
    )
    limit: int = Field(default=10, ge=1, le=SEARCH_LIMIT_MAX, description="Most reports to return.")


class SearchSegment(BaseModel):
    """A run of a snippet's text, and whether it is a word the search matched."""

    text: str
    matched: bool = False


class ReportSearchMatch(BaseModel):
    """One piece of a report that matched, best first."""

    kind: Literal["name", "heading", "caption", "markdown", "cypher"] | str = Field(
        description="Where the text came from: the report name, a row heading, a panel caption, markdown, or a query."
    )
    heading: str | None = Field(default=None, description="The section, row or query name the text sits under.")
    snippet: str = Field(description="The matching text, shortened around the matched terms.")
    segments: list[SearchSegment] = Field(
        default_factory=list,
        description="The snippet as runs of text, marking the words the search matched; joined, they are the snippet.",
    )


class ReportSearchResult(BaseModel):
    report: ReportListItem
    score: float = Field(description="Relevance; only meaningful relative to the other results of one search.")
    matches: list[ReportSearchMatch]


class ReportSearchResponse(BaseModel):
    query: str
    results: list[ReportSearchResult]


#: The tabs of the search page, each a family of resources gated by one read permission.
SearchSection = Literal["reports", "spaces", "workflows", "toolsets", "plugins", "scheduled_chats"]

#: Every kind of record search finds besides reports, which have their own result shape.
ResourceKind = Literal["space", "subspace", "workflow", "toolset", "tool", "plugin", "skill", "scheduled_chat"]

#: What a suggestion can name: any resource, or a report.
SuggestionKind = Literal[
    "report", "space", "subspace", "workflow", "toolset", "tool", "plugin", "skill", "scheduled_chat"
]

SUGGEST_QUERY_MAX_CHARS = 200
SUGGEST_LIMIT_MAX = 20


class SearchRequest(BaseModel):
    """A search across every kind of record the caller may read."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(
        min_length=1,
        max_length=SEARCH_QUERY_MAX_CHARS,
        description="Words to find. Quoted phrases, OR, and -word to exclude a word are supported.",
    )
    limit: int = Field(default=25, ge=1, le=SEARCH_LIMIT_MAX, description="Most results to return per section.")


class ResourceSearchResult(BaseModel):
    """A record other than a report that matched, with the text that matched marked."""

    kind: ResourceKind
    section: SearchSection
    id: str = Field(description="The record's id: a space_id, workflow id, toolset_id, tool_id and so on.")
    name: str
    name_segments: list[SearchSegment] = Field(
        default_factory=list, description="The name as runs of text, marking the words the search matched."
    )
    parent_id: str | None = Field(
        default=None,
        description="The record this one belongs to: a sub-space's space, a tool's toolset, a skill's plugin.",
    )
    parent_name: str | None = None
    snippet: str | None = Field(default=None, description="The matching part of the description or prompt.")
    segments: list[SearchSegment] = Field(
        default_factory=list, description="The snippet as runs of text, marking the words the search matched."
    )
    enabled: bool | None = Field(default=None, description="Whether it is enabled, for kinds that can be disabled.")
    updated_at: str
    updated_by: str | None = None
    score: float = Field(description="Relevance; only meaningful relative to the other results of one search.")


class SearchResponse(BaseModel):
    query: str
    sections: list[SearchSection] = Field(description="The sections searched: those the caller may read.")
    reports: list[ReportSearchResult]
    resources: list[ResourceSearchResult] = Field(description="Best first within each section.")
    truncated: list[SearchSection] = Field(default_factory=list, description="Sections with more matches than `limit`.")


class SuggestRequest(BaseModel):
    """Names starting or containing what has been typed so far."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=SUGGEST_QUERY_MAX_CHARS)
    limit: int = Field(default=8, ge=1, le=SUGGEST_LIMIT_MAX)


class SearchSuggestion(BaseModel):
    kind: SuggestionKind
    id: str
    name: str
    name_segments: list[SearchSegment] = Field(default_factory=list)
    parent_id: str | None = None
    parent_name: str | None = None


class SuggestResponse(BaseModel):
    query: str
    suggestions: list[SearchSuggestion]
