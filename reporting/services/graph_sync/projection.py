"""Turn store records into the nodes graph sync writes. Pure: no I/O.

Each function returns ``None`` for a record that must not be in the graph, and
the caller deletes whatever is there. That decision lives here, next to the
field list, so what qualifies and what is copied are reviewed together.

The graph gets metadata only. Report text is searched in PostgreSQL, where the
caller's own access is applied (STO-018).
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from reporting.schema.graph_sync import ReportGraphMetadata
from reporting.schema.space_config import SpaceListItem, SubspaceItem
from reporting.services.graph_sync.datasets import REPORTS, SPACES


@dataclass(frozen=True)
class NodeProjection:
    """One node to upsert."""

    node_id: str
    props: dict[str, Any]

    @property
    def content_hash(self) -> str:
        return str(self.props["seizu_content_hash"])


def _hashed(node_id: str, props: dict[str, Any]) -> NodeProjection:
    digest = hashlib.sha256(json.dumps(props, sort_keys=True, default=str).encode()).hexdigest()
    return NodeProjection(node_id=node_id, props={**props, "seizu_content_hash": digest})


def project_report(report: ReportGraphMetadata | None) -> NodeProjection | None:
    """The node a report becomes, or None if it must not be in the graph.

    Only public reports qualify. This re-checks the scope itself rather than
    trusting the caller's query: a private report in the graph would be readable
    by everyone with graph access.
    """
    if report is None or report.scope != "public":
        return None
    return _hashed(
        report.report_id,
        {
            "report_id": report.report_id,
            "name": report.name,
            "version": report.version,
            "version_saved_at": report.version_saved_at,
            "space_id": report.space_id,
            "subspace_id": report.subspace_id,
            "seizu_dataset": REPORTS.name,
        },
    )


def project_space(space: SpaceListItem | None) -> NodeProjection | None:
    if space is None:
        return None
    return _hashed(
        space.space_id,
        {
            "space_id": space.space_id,
            "name": space.name,
            "description": space.description,
            "seizu_dataset": SPACES.name,
        },
    )


def project_subspace(subspace: SubspaceItem | None) -> NodeProjection | None:
    if subspace is None:
        return None
    return _hashed(
        subspace.subspace_id,
        {
            "subspace_id": subspace.subspace_id,
            "name": subspace.name,
            "space_id": subspace.space_id,
            "seizu_dataset": SPACES.name,
        },
    )
