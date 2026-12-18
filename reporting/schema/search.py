"""Models for searching Seizu's own records."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from reporting.schema.report_config import ReportListItem

SEARCH_QUERY_MAX_CHARS = 500
SEARCH_LIMIT_MAX = 50


class SearchTimeoutError(Exception):
    """The search did not finish within ``REPORT_SEARCH_TIMEOUT_SECONDS``."""


class ReportSearchRequest(BaseModel):
    """One search, validated the same way for the REST API and the MCP tool."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(
        min_length=1,
        max_length=SEARCH_QUERY_MAX_CHARS,
        description="Words to find. Quoted phrases, OR, and -word to exclude a word are supported.",
    )
    limit: int = Field(default=10, ge=1, le=SEARCH_LIMIT_MAX, description="Most reports to return.")


class ReportSearchSegment(BaseModel):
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
    segments: list[ReportSearchSegment] = Field(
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
