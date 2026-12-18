"""The Cypher graph sync runs. Every write here touches only Seizu*-labelled nodes.

Cartography owns the rest of the graph and cleans it up on its own schedule, so
two rules keep the two writers apart: graph sync never deletes or modifies a
node without a ``Seizu`` label, and it uses only ``SEIZU_``-prefixed
relationship types, which no cartography cleanup job matches. A unit test
reads the statements below to hold the first rule.

Every node belongs to one installation. Its ``deployment_id`` is part of its
key and of every match here, and a ``SeizuInstance`` node links to all of them
with ``SEIZU_RESOURCE``, so installations sharing a graph never read, link or
delete each other's nodes.
"""

import re
from datetime import UTC, datetime
from typing import Any

from reporting import settings
from reporting.services.deployment import deployment_id
from reporting.services.graph_sync import neo4j_client
from reporting.services.graph_sync.datasets import ALL_LABELS
from reporting.services.graph_sync.projection import NodeProjection

#: The property that identifies each label's node within its installation: the
#: same name as the PostgreSQL column it copies, never ``id``, which reads as
#: Neo4j's own.
KEY_PROPERTIES: dict[str, str] = {
    "SeizuReport": "report_id",
    "SeizuSpace": "space_id",
    "SeizuSubspace": "subspace_id",
}

#: The node every synced node of one installation hangs from. It belongs to no
#: dataset: an enabled reconcile creates it and a purge that leaves it with no
#: ``SEIZU_RESOURCE`` edges removes it.
INSTANCE_LABEL = "SeizuInstance"

#: Every label graph sync writes.
OWNED_LABELS: frozenset[str] = ALL_LABELS | {INSTANCE_LABEL}

SCHEMA_STATEMENTS: tuple[str, ...] = (
    "CREATE CONSTRAINT seizu_instance_key IF NOT EXISTS FOR (n:SeizuInstance) REQUIRE n.deployment_id IS UNIQUE",
    "CREATE CONSTRAINT seizu_report_key IF NOT EXISTS "
    "FOR (n:SeizuReport) REQUIRE (n.deployment_id, n.report_id) IS UNIQUE",
    "CREATE CONSTRAINT seizu_space_key IF NOT EXISTS "
    "FOR (n:SeizuSpace) REQUIRE (n.deployment_id, n.space_id) IS UNIQUE",
    "CREATE CONSTRAINT seizu_subspace_key IF NOT EXISTS "
    "FOR (n:SeizuSubspace) REQUIRE (n.deployment_id, n.subspace_id) IS UNIQUE",
    "CREATE INDEX seizu_report_in_space IF NOT EXISTS FOR (n:SeizuReport) ON (n.deployment_id, n.space_id)",
    "CREATE INDEX seizu_report_in_subspace IF NOT EXISTS FOR (n:SeizuReport) ON (n.deployment_id, n.subspace_id)",
    "CREATE INDEX seizu_subspace_in_space IF NOT EXISTS FOR (n:SeizuSubspace) ON (n.deployment_id, n.space_id)",
)

# --- The installation -------------------------------------------------------

UPSERT_INSTANCE = """
MERGE (i:SeizuInstance {deployment_id: $deployment_id})
SET i.public_url = $public_url, i.seizu_synced_at = $synced_at
"""

DELETE_INSTANCE_IF_EMPTY = """
MATCH (i:SeizuInstance {deployment_id: $deployment_id})
WHERE NOT EXISTS { (i)-[:SEIZU_RESOURCE]->() }
DELETE i
"""

# --- Reports ----------------------------------------------------------------

UPSERT_REPORT = """
MERGE (i:SeizuInstance {deployment_id: $deployment_id})
MERGE (r:SeizuReport {deployment_id: $deployment_id, report_id: $id})
SET r = $props, r.seizu_synced_at = $synced_at
MERGE (i)-[:SEIZU_RESOURCE]->(r)
"""

LINK_REPORT_TO_SPACES = """
MATCH (r:SeizuReport {deployment_id: $deployment_id, report_id: $id})
OPTIONAL MATCH (r)-[old:SEIZU_IN_SPACE|SEIZU_IN_SUBSPACE]->()
DELETE old
WITH DISTINCT r
OPTIONAL MATCH (s:SeizuSpace {deployment_id: $deployment_id, space_id: r.space_id})
OPTIONAL MATCH (ss:SeizuSubspace {deployment_id: $deployment_id, subspace_id: r.subspace_id})
FOREACH (_ IN CASE WHEN s IS NULL THEN [] ELSE [1] END | MERGE (r)-[:SEIZU_IN_SPACE]->(s))
FOREACH (_ IN CASE WHEN ss IS NULL THEN [] ELSE [1] END | MERGE (r)-[:SEIZU_IN_SUBSPACE]->(ss))
"""

DELETE_REPORT = "MATCH (r:SeizuReport {deployment_id: $deployment_id, report_id: $id}) DETACH DELETE r"

# --- Spaces -----------------------------------------------------------------

UPSERT_SPACE = """
MERGE (i:SeizuInstance {deployment_id: $deployment_id})
MERGE (s:SeizuSpace {deployment_id: $deployment_id, space_id: $id})
SET s = $props, s.seizu_synced_at = $synced_at
MERGE (i)-[:SEIZU_RESOURCE]->(s)
"""

LINK_SPACE_MEMBERS = """
MATCH (s:SeizuSpace {deployment_id: $deployment_id, space_id: $id})
MATCH (r:SeizuReport {deployment_id: $deployment_id, space_id: $id})
MERGE (r)-[:SEIZU_IN_SPACE]->(s)
"""

LINK_SPACE_SUBSPACES = """
MATCH (s:SeizuSpace {deployment_id: $deployment_id, space_id: $id})
MATCH (ss:SeizuSubspace {deployment_id: $deployment_id, space_id: $id})
MERGE (ss)-[:SEIZU_PART_OF]->(s)
"""

DELETE_SPACE = "MATCH (s:SeizuSpace {deployment_id: $deployment_id, space_id: $id}) DETACH DELETE s"

UPSERT_SUBSPACE = """
MERGE (i:SeizuInstance {deployment_id: $deployment_id})
MERGE (ss:SeizuSubspace {deployment_id: $deployment_id, subspace_id: $id})
SET ss = $props, ss.seizu_synced_at = $synced_at
MERGE (i)-[:SEIZU_RESOURCE]->(ss)
WITH ss
OPTIONAL MATCH (ss)-[old:SEIZU_PART_OF]->()
DELETE old
WITH DISTINCT ss
OPTIONAL MATCH (s:SeizuSpace {deployment_id: $deployment_id, space_id: ss.space_id})
FOREACH (_ IN CASE WHEN s IS NULL THEN [] ELSE [1] END | MERGE (ss)-[:SEIZU_PART_OF]->(s))
"""

LINK_SUBSPACE_MEMBERS = """
MATCH (ss:SeizuSubspace {deployment_id: $deployment_id, subspace_id: $id})
MATCH (r:SeizuReport {deployment_id: $deployment_id, subspace_id: $id})
MERGE (r)-[:SEIZU_IN_SUBSPACE]->(ss)
"""

DELETE_SUBSPACE = "MATCH (ss:SeizuSubspace {deployment_id: $deployment_id, subspace_id: $id}) DETACH DELETE ss"

# --- Whole datasets ---------------------------------------------------------

#: Label-parameterised; the label is checked against ALL_LABELS before use, and
#: ``{key}`` is that label's key property from KEY_PROPERTIES.
PURGE_BATCH_TEMPLATE = """
MATCH (n:{label} {{deployment_id: $deployment_id}})
WHERE n.seizu_dataset = $dataset
WITH n LIMIT $limit
DETACH DELETE n
RETURN count(*) AS changed
"""

LIST_SYNCED_TEMPLATE = """
MATCH (n:{label} {{deployment_id: $deployment_id}})
WHERE n.seizu_dataset = $dataset
RETURN n.{key} AS id, n.seizu_content_hash AS content_hash
"""

#: Repairs of the edges, each derived from node properties: delete what the
#: properties no longer name, create what they name but is missing. Each returns
#: how many edges it changed, at most ``$limit``, and touches nothing when the
#: graph is consistent. Every one stays inside this installation's nodes.
REPAIR_LINK_STATEMENTS: tuple[str, ...] = (
    """
MATCH (r:SeizuReport {deployment_id: $deployment_id})-[e:SEIZU_IN_SPACE]->(s:SeizuSpace)
WHERE r.space_id IS NULL OR r.space_id <> s.space_id OR s.deployment_id <> $deployment_id
WITH e LIMIT $limit
DELETE e
RETURN count(*) AS changed
""",
    """
MATCH (r:SeizuReport {deployment_id: $deployment_id})-[e:SEIZU_IN_SUBSPACE]->(ss:SeizuSubspace)
WHERE r.subspace_id IS NULL OR r.subspace_id <> ss.subspace_id OR ss.deployment_id <> $deployment_id
WITH e LIMIT $limit
DELETE e
RETURN count(*) AS changed
""",
    """
MATCH (ss:SeizuSubspace {deployment_id: $deployment_id})-[e:SEIZU_PART_OF]->(s:SeizuSpace)
WHERE ss.space_id IS NULL OR ss.space_id <> s.space_id OR s.deployment_id <> $deployment_id
WITH e LIMIT $limit
DELETE e
RETURN count(*) AS changed
""",
    """
MATCH (r:SeizuReport {deployment_id: $deployment_id})
WHERE r.space_id IS NOT NULL
MATCH (s:SeizuSpace {deployment_id: $deployment_id, space_id: r.space_id})
WHERE NOT EXISTS { (r)-[:SEIZU_IN_SPACE]->(s) }
WITH r, s LIMIT $limit
MERGE (r)-[:SEIZU_IN_SPACE]->(s)
RETURN count(*) AS changed
""",
    """
MATCH (r:SeizuReport {deployment_id: $deployment_id})
WHERE r.subspace_id IS NOT NULL
MATCH (ss:SeizuSubspace {deployment_id: $deployment_id, subspace_id: r.subspace_id})
WHERE NOT EXISTS { (r)-[:SEIZU_IN_SUBSPACE]->(ss) }
WITH r, ss LIMIT $limit
MERGE (r)-[:SEIZU_IN_SUBSPACE]->(ss)
RETURN count(*) AS changed
""",
    """
MATCH (ss:SeizuSubspace {deployment_id: $deployment_id})
WHERE ss.space_id IS NOT NULL
MATCH (s:SeizuSpace {deployment_id: $deployment_id, space_id: ss.space_id})
WHERE NOT EXISTS { (ss)-[:SEIZU_PART_OF]->(s) }
WITH ss, s LIMIT $limit
MERGE (ss)-[:SEIZU_PART_OF]->(s)
RETURN count(*) AS changed
""",
    *(
        f"""
MATCH (i:SeizuInstance {{deployment_id: $deployment_id}})
MATCH (n:{label} {{deployment_id: $deployment_id}})
WHERE NOT EXISTS {{ (i)-[:SEIZU_RESOURCE]->(n) }}
WITH i, n LIMIT $limit
MERGE (i)-[:SEIZU_RESOURCE]->(n)
RETURN count(*) AS changed
"""
        for label in KEY_PROPERTIES
    ),
)

_PURGE_BATCH_SIZE = 1000
_LABEL = re.compile(r"^Seizu[A-Za-z]+$")


def _labelled(template: str, label: str) -> str:
    # Labels cannot be parameters, so this is the one interpolation into Cypher;
    # only a label graph sync owns may reach it.
    if label not in ALL_LABELS or label not in KEY_PROPERTIES or not _LABEL.match(label):
        raise ValueError(f"not a graph sync label: {label!r}")
    return template.format(label=label, key=KEY_PROPERTIES[label])


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


def _scope(**params: Any) -> dict[str, Any]:
    """``params`` plus this installation's id, which every statement matches on."""
    return {"deployment_id": deployment_id(), **params}


def _node_params(projection: NodeProjection) -> tuple[dict[str, Any], dict[str, Any]]:
    """The upsert's parameters, then the parameters of the links that follow it."""
    params = _scope(id=projection.node_id, synced_at=_now())
    # SET n = $props replaces every property, so the key's half carried by the
    # installation must be in it too.
    return {**params, "props": {**projection.props, "deployment_id": params["deployment_id"]}}, params


async def ensure_schema() -> None:
    """Create graph sync's constraints and indexes; idempotent.

    Skipped when ``GRAPH_SYNC_MANAGE_SCHEMA`` is off, for deployments that give
    graph sync no schema privilege and create these with another identity.
    """
    if not settings.GRAPH_SYNC_MANAGE_SCHEMA:
        return
    for statement in SCHEMA_STATEMENTS:
        # One transaction each: Neo4j refuses schema changes mixed with others.
        await neo4j_client.run_write([(statement, {})])


async def upsert_instance() -> None:
    """Create or refresh this installation's ``SeizuInstance`` node."""
    params = _scope(public_url=settings.SEIZU_PUBLIC_URL or None, synced_at=_now())
    await neo4j_client.run_write([(UPSERT_INSTANCE, params)])


async def delete_instance_if_empty() -> None:
    """Remove this installation's node once no synced node hangs from it."""
    await neo4j_client.run_write([(DELETE_INSTANCE_IF_EMPTY, _scope())])


async def upsert_report(projection: NodeProjection) -> None:
    upsert, link = _node_params(projection)
    await neo4j_client.run_write([(UPSERT_REPORT, upsert), (LINK_REPORT_TO_SPACES, link)])


async def delete_report(report_id: str) -> None:
    await neo4j_client.run_write([(DELETE_REPORT, _scope(id=report_id))])


async def upsert_space(projection: NodeProjection) -> None:
    upsert, link = _node_params(projection)
    await neo4j_client.run_write([(UPSERT_SPACE, upsert), (LINK_SPACE_MEMBERS, link), (LINK_SPACE_SUBSPACES, link)])


async def delete_space(space_id: str) -> None:
    await neo4j_client.run_write([(DELETE_SPACE, _scope(id=space_id))])


async def upsert_subspace(projection: NodeProjection) -> None:
    upsert, link = _node_params(projection)
    await neo4j_client.run_write([(UPSERT_SUBSPACE, upsert), (LINK_SUBSPACE_MEMBERS, link)])


async def delete_subspace(subspace_id: str) -> None:
    await neo4j_client.run_write([(DELETE_SUBSPACE, _scope(id=subspace_id))])


async def list_synced(label: str, dataset: str) -> dict[str, str | None]:
    """``{key: content_hash}`` for every node of ``label`` this installation's dataset wrote."""
    records = await neo4j_client.run_read(_labelled(LIST_SYNCED_TEMPLATE, label), _scope(dataset=dataset))
    return {record["id"]: record["content_hash"] for record in records if record["id"] is not None}


async def purge(label: str, dataset: str) -> int:
    """Delete every node of ``label`` this installation's dataset wrote, in bounded batches."""
    return await _changed_in_batches(_labelled(PURGE_BATCH_TEMPLATE, label), _scope(dataset=dataset), _PURGE_BATCH_SIZE)


async def _changed_in_batches(statement: str, parameters: dict[str, Any], batch_size: int) -> int:
    total = 0
    while True:
        results = await neo4j_client.run_write([(statement, {**parameters, "limit": batch_size})])
        record = results[0][0] if results and results[0] else None
        changed = int(record["changed"]) if record is not None else 0
        total += changed
        if changed < batch_size:
            return total


async def repair_links() -> int:
    """Make every edge of this installation's nodes match the properties it derives from."""
    return sum(
        [await _changed_in_batches(statement, _scope(), _PURGE_BATCH_SIZE) for statement in REPAIR_LINK_STATEMENTS]
    )
