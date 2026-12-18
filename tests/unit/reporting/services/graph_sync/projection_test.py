"""What a report, space or sub-space becomes in the graph -- and what never does."""

import json

from reporting.schema.graph_sync import ReportGraphMetadata
from reporting.schema.space_config import SpaceListItem, SubspaceItem
from reporting.services.graph_sync.projection import project_report, project_space, project_subspace

_NOW = "2026-01-01T00:00:00+00:00"


def _report(scope: str = "public", **overrides) -> ReportGraphMetadata:
    values = {
        "report_id": "r1",
        "name": "CVE overview",
        "version": 3,
        "version_saved_at": _NOW,
        "space_id": "s1",
        "subspace_id": None,
        "scope": scope,
    }
    values.update(overrides)
    return ReportGraphMetadata(**values)


def test_a_private_report_never_projects():
    """A draft in the graph would be readable by everyone with graph access."""
    assert project_report(_report(scope="private")) is None
    assert project_report(None) is None


def test_a_public_report_projects_metadata_only():
    projection = project_report(_report())
    assert projection is not None
    assert projection.props == {
        "report_id": "r1",
        "name": "CVE overview",
        "version": 3,
        "version_saved_at": _NOW,
        "space_id": "s1",
        "subspace_id": None,
        "seizu_dataset": "reports",
        "seizu_content_hash": projection.content_hash,
    }


def test_graph_sync_cannot_read_contents_identities_or_comments():
    """It reads reports through a model that has no field for any of them."""
    fields = set(ReportGraphMetadata.model_fields)
    assert fields == {"report_id", "name", "version", "version_saved_at", "space_id", "subspace_id", "scope"}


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
    assert sub.props == {**sub.props, "subspace_id": "ss1", "space_id": "s1", "seizu_dataset": "spaces"}
    # Keyed by named ids, never a bare `id`, which reads as Neo4j's own.
    assert projection.props["space_id"] == "s1"
    report = project_report(_report())
    assert report is not None and report.props["report_id"] == report.node_id
    assert all("id" not in p.props for p in (projection, sub, report))
    assert project_space(None) is None and project_subspace(None) is None
