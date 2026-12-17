"""The Cypher graph sync runs. Every write here touches only Seizu*-labelled nodes.

Cartography owns the rest of the graph and cleans it up on its own schedule, so
two rules keep the two writers apart: graph sync never deletes or modifies a
node without a ``Seizu`` label, and it uses only ``SEIZU_``-prefixed
relationship types, which no cartography cleanup job matches. A unit test
reads the statements below to hold the first rule.
"""

import re
from datetime import UTC, datetime
from typing import Any

from reporting.services import reporting_neo4j
from reporting.services.graph_sync.datasets import ALL_LABELS
from reporting.services.graph_sync.projection import NodeProjection

SCHEMA_STATEMENTS: tuple[str, ...] = (
    "CREATE CONSTRAINT seizu_report_id IF NOT EXISTS FOR (n:SeizuReport) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT seizu_space_id IF NOT EXISTS FOR (n:SeizuSpace) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT seizu_subspace_id IF NOT EXISTS FOR (n:SeizuSubspace) REQUIRE n.id IS UNIQUE",
    "CREATE INDEX seizu_report_space IF NOT EXISTS FOR (n:SeizuReport) ON (n.space_id)",
    "CREATE INDEX seizu_report_subspace IF NOT EXISTS FOR (n:SeizuReport) ON (n.subspace_id)",
    "CREATE INDEX seizu_subspace_space IF NOT EXISTS FOR (n:SeizuSubspace) ON (n.space_id)",
)

# --- Reports ----------------------------------------------------------------

UPSERT_REPORT = """
MERGE (r:SeizuReport {id: $id})
SET r = $props, r.seizu_synced_at = $synced_at
"""

LINK_REPORT_TO_SPACES = """
MATCH (r:SeizuReport {id: $id})
OPTIONAL MATCH (r)-[old:SEIZU_IN_SPACE|SEIZU_IN_SUBSPACE]->()
DELETE old
WITH DISTINCT r
OPTIONAL MATCH (s:SeizuSpace {id: r.space_id})
OPTIONAL MATCH (ss:SeizuSubspace {id: r.subspace_id})
FOREACH (_ IN CASE WHEN s IS NULL THEN [] ELSE [1] END | MERGE (r)-[:SEIZU_IN_SPACE]->(s))
FOREACH (_ IN CASE WHEN ss IS NULL THEN [] ELSE [1] END | MERGE (r)-[:SEIZU_IN_SUBSPACE]->(ss))
"""

DELETE_REPORT = "MATCH (r:SeizuReport {id: $id}) DETACH DELETE r"

# --- Spaces -----------------------------------------------------------------

UPSERT_SPACE = """
MERGE (s:SeizuSpace {id: $id})
SET s = $props, s.seizu_synced_at = $synced_at
"""

LINK_SPACE_MEMBERS = """
MATCH (s:SeizuSpace {id: $id})
MATCH (r:SeizuReport {space_id: $id})
MERGE (r)-[:SEIZU_IN_SPACE]->(s)
"""

LINK_SPACE_SUBSPACES = """
MATCH (s:SeizuSpace {id: $id})
MATCH (ss:SeizuSubspace {space_id: $id})
MERGE (ss)-[:SEIZU_PART_OF]->(s)
"""

DELETE_SPACE = "MATCH (s:SeizuSpace {id: $id}) DETACH DELETE s"

UPSERT_SUBSPACE = """
MERGE (ss:SeizuSubspace {id: $id})
SET ss = $props, ss.seizu_synced_at = $synced_at
WITH ss
OPTIONAL MATCH (ss)-[old:SEIZU_PART_OF]->()
DELETE old
WITH DISTINCT ss
OPTIONAL MATCH (s:SeizuSpace {id: ss.space_id})
FOREACH (_ IN CASE WHEN s IS NULL THEN [] ELSE [1] END | MERGE (ss)-[:SEIZU_PART_OF]->(s))
"""

LINK_SUBSPACE_MEMBERS = """
MATCH (ss:SeizuSubspace {id: $id})
MATCH (r:SeizuReport {subspace_id: $id})
MERGE (r)-[:SEIZU_IN_SUBSPACE]->(ss)
"""

DELETE_SUBSPACE = "MATCH (ss:SeizuSubspace {id: $id}) DETACH DELETE ss"

# --- Whole datasets ---------------------------------------------------------

#: Label-parameterised; the label is checked against ALL_LABELS before use.
PURGE_BATCH_TEMPLATE = """
MATCH (n:{label})
WHERE n.seizu_dataset = $dataset
WITH n LIMIT $limit
DETACH DELETE n
RETURN count(*) AS deleted
"""

LIST_SYNCED_TEMPLATE = """
MATCH (n:{label})
WHERE n.seizu_dataset = $dataset
RETURN n.id AS id, n.seizu_content_hash AS content_hash
"""

_PURGE_BATCH_SIZE = 1000
_LABEL = re.compile(r"^Seizu[A-Za-z]+$")


def _labelled(template: str, label: str) -> str:
    # Labels cannot be parameters, so this is the one interpolation into Cypher;
    # only a label graph sync owns may reach it.
    if label not in ALL_LABELS or not _LABEL.match(label):
        raise ValueError(f"not a graph sync label: {label!r}")
    return template.format(label=label)


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


async def ensure_schema() -> None:
    """Create graph sync's constraints and indexes; idempotent."""
    for statement in SCHEMA_STATEMENTS:
        # One transaction each: Neo4j refuses schema changes mixed with others.
        await reporting_neo4j.run_write([(statement, {})])


async def upsert_report(projection: NodeProjection) -> None:
    params: dict[str, Any] = {"id": projection.node_id, "synced_at": _now()}
    await reporting_neo4j.run_write(
        [
            (UPSERT_REPORT, {**params, "props": projection.props}),
            (LINK_REPORT_TO_SPACES, params),
        ]
    )


async def delete_report(report_id: str) -> None:
    await reporting_neo4j.run_write([(DELETE_REPORT, {"id": report_id})])


async def upsert_space(projection: NodeProjection) -> None:
    params: dict[str, Any] = {"id": projection.node_id, "synced_at": _now()}
    await reporting_neo4j.run_write(
        [
            (UPSERT_SPACE, {**params, "props": projection.props}),
            (LINK_SPACE_MEMBERS, params),
            (LINK_SPACE_SUBSPACES, params),
        ]
    )


async def delete_space(space_id: str) -> None:
    await reporting_neo4j.run_write([(DELETE_SPACE, {"id": space_id})])


async def upsert_subspace(projection: NodeProjection) -> None:
    params: dict[str, Any] = {"id": projection.node_id, "synced_at": _now()}
    await reporting_neo4j.run_write(
        [
            (UPSERT_SUBSPACE, {**params, "props": projection.props}),
            (LINK_SUBSPACE_MEMBERS, params),
        ]
    )


async def delete_subspace(subspace_id: str) -> None:
    await reporting_neo4j.run_write([(DELETE_SUBSPACE, {"id": subspace_id})])


async def list_synced(label: str, dataset: str) -> dict[str, str | None]:
    """``{id: content_hash}`` for every node of ``label`` this dataset wrote."""
    records = await reporting_neo4j.run_query(_labelled(LIST_SYNCED_TEMPLATE, label), {"dataset": dataset})
    return {record["id"]: record["content_hash"] for record in records if record["id"] is not None}


async def purge(label: str, dataset: str) -> int:
    """Delete every node of ``label`` this dataset wrote, in bounded batches."""
    statement = _labelled(PURGE_BATCH_TEMPLATE, label)
    total = 0
    while True:
        results = await reporting_neo4j.run_write([(statement, {"dataset": dataset, "limit": _PURGE_BATCH_SIZE})])
        deleted = int(results[0][0]["deleted"]) if results and results[0] else 0
        total += deleted
        if deleted < _PURGE_BATCH_SIZE:
            return total
