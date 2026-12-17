"""Models for searching Seizu's own records."""

from typing import Literal

from pydantic import BaseModel, Field

from reporting.schema.report_config import ReportListItem


class ReportSearchMatch(BaseModel):
    """One piece of a report that matched, best first."""

    kind: Literal["name", "heading", "caption", "markdown", "cypher"] | str = Field(
        description="Where the text came from: the report name, a row heading, a panel caption, markdown, or a query."
    )
    heading: str | None = Field(default=None, description="The section, row or query name the text sits under.")
    snippet: str = Field(description="The matching text, shortened around the matched terms.")


class ReportSearchResult(BaseModel):
    report: ReportListItem
    score: float = Field(description="Relevance; only meaningful relative to the other results of one search.")
    matches: list[ReportSearchMatch]


class ReportSearchResponse(BaseModel):
    query: str
    results: list[ReportSearchResult]
