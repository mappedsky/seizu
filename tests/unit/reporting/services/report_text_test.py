"""What report search indexes from a report's config."""

import pytest

from reporting.services.report_text import MAX_HEADING_CHARS, chunk_markdown, report_chunks

_CONFIG = {
    "name": "CVE overview",
    "queries": {"cves-total": "MATCH (c:CVE) RETURN count(c) AS total"},
    "inputs": [{"input_id": "sev", "label": "Severity", "cypher": "MATCH (c:CVE) RETURN c.severity AS value"}],
    "rows": [
        {
            "name": "Summary",
            "panels": [
                {"type": "count", "cypher": "cves-total", "caption": "Total CVEs"},
                {"type": "markdown", "markdown": "# Triage\n\nPatch criticals first.\n\nThen highs."},
                {"type": "table", "cypher": "MATCH (r:GitHubRepository) RETURN r.name", "caption": "Repos"},
            ],
        }
    ],
}


def test_a_report_yields_its_name_labels_prose_and_queries():
    chunks = [(c.kind, c.heading, c.text) for c in report_chunks("CVE overview", _CONFIG)]
    assert chunks[0] == ("name", None, "CVE overview")
    assert ("cypher", "cves-total", "MATCH (c:CVE) RETURN count(c) AS total") in chunks
    assert ("cypher", "Severity", "MATCH (c:CVE) RETURN c.severity AS value") in chunks
    assert ("heading", None, "Summary") in chunks
    assert ("caption", "Summary", "Total CVEs") in chunks
    assert ("markdown", "Triage", "Patch criticals first.\n\nThen highs.") in chunks
    assert ("cypher", "Repos", "MATCH (r:GitHubRepository) RETURN r.name") in chunks
    # A reference to a named query is indexed once, under the query's name.
    assert all(text != "cves-total" for _, _, text in chunks)


def test_a_malformed_config_still_yields_what_it_can():
    chunks = report_chunks("R", {"rows": ["junk", {"panels": [None, {"caption": "Kept"}]}], "queries": "junk"})
    assert [c.text for c in chunks] == ["R", "Kept"]


@pytest.mark.parametrize(
    "config",
    [
        {"inputs": 3, "rows": 7, "queries": ["x"]},
        {"rows": [{"name": 4, "panels": 5}]},
        {"rows": [{"panels": [{"caption": 1, "markdown": ["x"], "cypher": {"a": 1}}]}]},
        {"inputs": [{"cypher": 2, "label": None}]},
        ["not", "a", "dict"],
        None,
        "text",
    ],
)
def test_legacy_configs_of_any_shape_never_raise(config):
    """Stored configs were never validated; indexing one must not fail a startup."""
    assert [c.text for c in report_chunks("Legacy", config)] == ["Legacy"]


def test_markdown_is_chunked_by_heading_then_paragraph_within_the_limit():
    markdown = "Intro.\n\n## First\n\n" + ("word " * 30).strip() + "\n\n## Second\n\nShort."
    chunks = chunk_markdown(markdown, 60)
    assert chunks[0] == (None, "Intro.")
    assert {heading for heading, _ in chunks} == {None, "First", "Second"}
    assert all(len(text) <= 60 for _, text in chunks)
    assert chunks[-1] == ("Second", "Short.")


def test_headings_inside_code_fences_are_not_headings():
    assert chunk_markdown("```\n# not a heading\n```", 2000) == [(None, "```\n# not a heading\n```")]


def test_every_field_is_bounded_and_long_text_stays_searchable():
    long_cypher = "MATCH (n:Thing) " + " ".join(f"WITH n AS alias{i}" for i in range(2000)) + " RETURN tailmarker"
    config = {
        "queries": {"q" * 5000: long_cypher},
        "rows": [{"name": "row " * 3000, "panels": [{"caption": "cap " * 3000, "cypher": long_cypher + " "}]}],
    }
    chunks = report_chunks("name " * 3000, config, max_chars=2000)
    assert all(len(c.text) <= 2000 for c in chunks)
    assert all(c.heading is None or len(c.heading) <= MAX_HEADING_CHARS for c in chunks)
    # Split, not truncated: the end of a long query is still indexed.
    assert any("tailmarker" in c.text for c in chunks if c.kind == "cypher")
    assert {c.kind for c in chunks} == {"name", "cypher", "heading", "caption"}
