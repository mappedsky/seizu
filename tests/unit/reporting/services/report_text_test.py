"""What report search indexes from a report's config."""

from reporting.services.report_text import chunk_markdown, report_chunks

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


def test_markdown_is_chunked_by_heading_then_paragraph_within_the_limit():
    markdown = "Intro.\n\n## First\n\n" + ("word " * 30).strip() + "\n\n## Second\n\nShort."
    chunks = chunk_markdown(markdown, 60)
    assert chunks[0] == (None, "Intro.")
    assert {heading for heading, _ in chunks} == {None, "First", "Second"}
    assert all(len(text) <= 60 for _, text in chunks)
    assert chunks[-1] == ("Second", "Short.")


def test_headings_inside_code_fences_are_not_headings():
    assert chunk_markdown("```\n# not a heading\n```", 2000) == [(None, "```\n# not a heading\n```")]
