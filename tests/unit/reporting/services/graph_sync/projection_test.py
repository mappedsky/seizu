"""What a report, space or sub-space becomes in the graph -- and what never does."""

import json

from reporting.schema.report_config import ReportAccess, ReportVersion
from reporting.schema.space_config import SpaceListItem, SubspaceItem
from reporting.services.graph_sync.projection import project_report, project_space, project_subspace

_NOW = "2026-01-01T00:00:00+00:00"


def _report(scope: str = "public", config: dict | None = None, **overrides) -> ReportVersion:
    values = {
        "report_id": "r1",
        "name": "CVE overview",
        "version": 3,
        "config": config
        if config is not None
        else {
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
        },
        "created_at": _NOW,
        "created_by": "editor-user-id",
        "comment": "a private note about this version",
        "report_created_by": "author-user-id",
        "report_updated_by": "editor-user-id",
        "access": ReportAccess(scope=scope),
        "space_id": "s1",
        "subspace_id": None,
    }
    values.update(overrides)
    return ReportVersion(**values)


def test_a_private_report_never_projects():
    """A draft in the graph would be readable by everyone with graph access."""
    assert project_report(_report(scope="private")) is None
    assert project_report(None) is None


def test_a_public_report_projects_metadata_only():
    projection = project_report(_report())
    assert projection is not None
    assert projection.props == {
        "id": "r1",
        "name": "CVE overview",
        "version": 3,
        "version_saved_at": _NOW,
        "space_id": "s1",
        "subspace_id": None,
        "seizu_dataset": "reports",
        "seizu_content_hash": projection.content_hash,
    }


def test_contents_identities_and_version_comments_stay_out_of_the_graph():
    projection = project_report(_report())
    assert projection is not None
    serialized = json.dumps(projection.props)
    for secret in ("author-user-id", "editor-user-id", "a private note", "MATCH", "Patch criticals", "Total CVEs"):
        assert secret not in serialized


def test_the_content_hash_follows_metadata_and_membership():
    base = project_report(_report())
    moved = project_report(_report(space_id="s2"))
    same = project_report(_report())
    assert base is not None and moved is not None and same is not None
    assert base.content_hash == same.content_hash
    assert base.content_hash != moved.content_hash


def test_spaces_and_subspaces_project_without_identities():
    space = SpaceListItem(
        space_id="s1",
        name="Security",
        description="Security reports",
        overview_report_id="private-report",
        created_at=_NOW,
        updated_at=_NOW,
        created_by="author-user-id",
        updated_by="author-user-id",
    )
    projection = project_space(space)
    assert projection is not None
    assert projection.props["name"] == "Security"
    assert "author-user-id" not in json.dumps(projection.props)
    # The overview pointer can name a report the caller cannot see.
    assert "private-report" not in json.dumps(projection.props)

    subspace = SubspaceItem(
        subspace_id="ss1", space_id="s1", name="AWS", created_at=_NOW, updated_at=_NOW, created_by="author-user-id"
    )
    sub = project_subspace(subspace)
    assert sub is not None
    assert sub.props == {**sub.props, "id": "ss1", "space_id": "s1", "seizu_dataset": "spaces"}
    assert project_space(None) is None and project_subspace(None) is None
