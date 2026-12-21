"""The Cypher graph sync runs. Every write here touches only Seizu*-labelled nodes.

Cartography owns the rest of the graph and cleans it up on its own schedule, so
two rules keep the two writers apart: graph sync never creates, modifies or
deletes a node without a ``Seizu`` label, and it uses only ``SEIZU_``-prefixed
relationship types, which no cartography cleanup job matches. A cartography
node is only ever matched, as the far end of a ``SEIZU_`` edge. A unit test
reads the statements below to hold both rules.

Every node belongs to one installation. Its ``deployment_id`` is part of its
key and of every match here, and a ``SeizuInstance`` node links to all of them
with ``SEIZU_RESOURCE``, so installations sharing a graph never read, link or
delete each other's nodes (WF-020).

The statements are generated from :data:`NODE_SPECS` at import, from fixed
names only: nothing a user writes reaches the Cypher text.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from reporting import settings
from reporting.services import graph_engine
from reporting.services.deployment import deployment_id
from reporting.services.graph_engine import GraphEngine
from reporting.services.graph_sync import neo4j_client
from reporting.services.graph_sync.datasets import ALL_LABELS
from reporting.services.graph_sync.projection import NodeProjection


@dataclass(frozen=True)
class Link:
    """An edge to another Seizu node, derived from a property naming that node's key."""

    rel: str
    #: The property of the source node that holds the target's key.
    prop: str
    target: str
    #: Name of the ``(deployment_id, prop)`` index that finds a target's sources.
    index: str


@dataclass(frozen=True)
class NodeSpec:
    label: str
    #: The property that identifies the node within its installation: the same
    #: name as the record id it copies, never ``id``, which reads as Neo4j's own.
    key: str
    links: tuple[Link, ...] = ()


NODE_SPECS: dict[str, NodeSpec] = {
    spec.label: spec
    for spec in (
        NodeSpec(
            "SeizuReport",
            "report_id",
            (
                Link("SEIZU_IN_SPACE", "space_id", "SeizuSpace", "seizu_report_in_space"),
                Link("SEIZU_IN_SUBSPACE", "subspace_id", "SeizuSubspace", "seizu_report_in_subspace"),
            ),
        ),
        NodeSpec("SeizuSpace", "space_id"),
        NodeSpec(
            "SeizuSubspace",
            "subspace_id",
            (Link("SEIZU_PART_OF", "space_id", "SeizuSpace", "seizu_subspace_in_space"),),
        ),
        NodeSpec("SeizuWorkflow", "workflow_id"),
        NodeSpec("SeizuToolset", "toolset_id"),
        NodeSpec(
            "SeizuTool",
            "tool_id",
            (Link("SEIZU_PART_OF", "toolset_id", "SeizuToolset", "seizu_tool_in_toolset"),),
        ),
        NodeSpec("SeizuPlugin", "plugin_id"),
        NodeSpec(
            "SeizuSkill",
            "plugin_skill_id",
            (Link("SEIZU_PART_OF", "plugin_id", "SeizuPlugin", "seizu_skill_in_plugin"),),
        ),
        NodeSpec(
            "SeizuRemediation",
            "remediation_id",
            (
                Link("SEIZU_OPENED_BY", "workflow_id", "SeizuWorkflow", "seizu_remediation_by_workflow"),
                Link("SEIZU_SUPERSEDED_BY", "superseded_by", "SeizuRemediation", "seizu_remediation_superseded_by"),
            ),
        ),
    )
}

#: Each label's key property.
KEY_PROPERTIES: dict[str, str] = {label: spec.key for label, spec in NODE_SPECS.items()}

#: The node every synced node of one installation hangs from. It belongs to no
#: dataset: an enabled reconcile creates it and a purge that leaves it with no
#: ``SEIZU_RESOURCE`` edges removes it.
INSTANCE_LABEL = "SeizuInstance"

#: Every label graph sync writes.
OWNED_LABELS: frozenset[str] = ALL_LABELS | {INSTANCE_LABEL}

#: Cartography's ontology labels, which graph sync may only MATCH, as the far
#: end of a SEIZU_ edge. It never creates, sets or deletes one.
ONTOLOGY_LABELS: frozenset[str] = frozenset({"CodeRepository", "CVE"})

_SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
for _spec in NODE_SPECS.values():
    for _name in (_spec.label, _spec.key, *(v for link in _spec.links for v in (link.rel, link.prop, link.index))):
        assert _SAFE_NAME.match(_name), _name


def _snake(label: str) -> str:
    return label.removeprefix("Seizu").lower()


def _match(var: str, label: str, key: str | None = None, value: str = "$id") -> str:
    props = "deployment_id: $deployment_id" + (f", {key}: {value}" if key else "")
    return f"({var}:{label} {{{props}}})"


#: Every relationship type graph sync writes.
RELATIONSHIP_TYPES: frozenset[str] = frozenset(
    {"SEIZU_RESOURCE", "SEIZU_CHANGES", "SEIZU_ADDRESSES"}
    | {link.rel for spec in NODE_SPECS.values() for link in spec.links}
)

# --- Schema -----------------------------------------------------------------

#: Constraints and indexes. Every statement is idempotent.
CONSTRAINT_AND_INDEX_STATEMENTS: tuple[str, ...] = (
    "CREATE CONSTRAINT seizu_instance_key IF NOT EXISTS FOR (n:SeizuInstance) REQUIRE n.deployment_id IS UNIQUE",
    *(
        f"CREATE CONSTRAINT seizu_{_snake(spec.label)}_key IF NOT EXISTS "
        f"FOR (n:{spec.label}) REQUIRE (n.deployment_id, n.{spec.key}) IS UNIQUE"
        for spec in NODE_SPECS.values()
    ),
    *(
        f"CREATE INDEX {link.index} IF NOT EXISTS FOR (n:{spec.label}) ON (n.deployment_id, n.{link.prop})"
        for spec in NODE_SPECS.values()
        for link in spec.links
    ),
)

#: Neo4j Enterprise refuses the statement that first uses a relationship type,
#: even to a role granted it by name, so each type exists before graph sync
#: writes one (WF-022). Idempotent.
RELATIONSHIP_TYPE_STATEMENTS: tuple[str, ...] = tuple(
    f"CALL db.createRelationshipType('{rel}')" for rel in sorted(RELATIONSHIP_TYPES)
)

#: The whole schema on Neo4j: constraints and indexes, then the relationship types.
SCHEMA_STATEMENTS: tuple[str, ...] = CONSTRAINT_AND_INDEX_STATEMENTS + RELATIONSHIP_TYPE_STATEMENTS


def schema_statements(engine: GraphEngine) -> tuple[str, ...]:
    """Graph sync's schema on ``engine``.

    ArcadeDB has no procedure to create a relationship type and needs none: it
    creates the type with the first relationship written, for any user its
    group lets write that type (GE-004).
    """
    if engine is GraphEngine.ARCADEDB:
        return CONSTRAINT_AND_INDEX_STATEMENTS
    return SCHEMA_STATEMENTS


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

# --- One node ---------------------------------------------------------------


def _upsert(spec: NodeSpec) -> str:
    return f"""
MERGE (i:SeizuInstance {{deployment_id: $deployment_id}})
MERGE {_match("n", spec.label, spec.key)}
SET n = $props, n.seizu_synced_at = $synced_at
MERGE (i)-[:SEIZU_RESOURCE]->(n)
"""


def _link_out(spec: NodeSpec, link: Link) -> str:
    """Point the node's edge at whatever its property now names, if that node is synced."""
    target_key = NODE_SPECS[link.target].key
    return f"""
MATCH {_match("n", spec.label, spec.key)}
OPTIONAL MATCH (n)-[old:{link.rel}]->(:{link.target})
DELETE old
WITH DISTINCT n
OPTIONAL MATCH {_match("t", link.target, target_key, f"n.{link.prop}")}
FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END | MERGE (n)-[:{link.rel}]->(t))
"""


def _link_in(spec: NodeSpec, source: NodeSpec, link: Link) -> str:
    """Link the nodes already synced whose property names this one."""
    return f"""
MATCH {_match("t", spec.label, spec.key)}
MATCH {_match("n", source.label, link.prop)}
MERGE (n)-[:{link.rel}]->(t)
"""


#: The repositories of a ``:CVE`` node ``c``: its own neighbours, and those of the
#: findings that point to it. Both are matched without naming the finding's label,
#: which each source chooses.
_CVE_REPOSITORY = ("(c)--({0}:CodeRepository)", "(c)<-[:HAS_VULNERABILITY]-()--({0}:CodeRepository)")


def _in_repository(var: str, comparison: str) -> str:
    return " OR ".join(
        f"EXISTS {{ {pattern.format(var)} WHERE {var}._ont_url {comparison} m.repository_url }}"
        for pattern in _CVE_REPOSITORY
    )


#: Which ``:CVE`` node ``c`` a remediation ``m`` addresses, besides naming its
#: CVE id. Two kinds are left out: one reported only in CodeRepositories other
#: than the one the pull request changes, which is not one it addresses; and a
#: plain node of the deprecated ``cartography:cve`` feed, which cartography
#: deletes only while nothing but its own edges touch it (WF-017, WF-021). The
#: link, its repair and its stale-edge repair all use this one predicate.
ADDRESSES_FINDING = f"""NOT (labels(c) = ['CVE'] AND c._module_name = 'cartography:cve')
  AND ({_in_repository("own", "=")}
    OR NOT ({_in_repository("other", "<>")}))"""

#: The remediation's edges into cartography's ontology. They are replaced on
#: every upsert, and only ever MATCH the ontology nodes.
LINK_REMEDIATION_TO_ONTOLOGY = f"""
MATCH (m:SeizuRemediation {{deployment_id: $deployment_id, remediation_id: $id}})
OPTIONAL MATCH (m)-[old:SEIZU_CHANGES|SEIZU_ADDRESSES]->()
DELETE old
WITH DISTINCT m
OPTIONAL MATCH (repo:CodeRepository {{_ont_url: m.repository_url}})
FOREACH (_ IN CASE WHEN repo IS NULL THEN [] ELSE [1] END | MERGE (m)-[:SEIZU_CHANGES]->(repo))
WITH DISTINCT m
UNWIND coalesce(m.cve_ids, []) AS cve_id
MATCH (c:CVE {{_ont_cve_id: cve_id}})
WHERE {ADDRESSES_FINDING}
MERGE (m)-[:SEIZU_ADDRESSES]->(c)
"""

UPSERT: dict[str, str] = {label: _upsert(spec) for label, spec in NODE_SPECS.items()}

#: What follows an upsert in the same transaction: its own edges, then edges
#: from nodes that point at it.
LINKS: dict[str, tuple[str, ...]] = {
    label: (
        *(_link_out(spec, link) for link in spec.links),
        *(
            _link_in(spec, source, link)
            for source in NODE_SPECS.values()
            for link in source.links
            if link.target == label
        ),
        *((LINK_REMEDIATION_TO_ONTOLOGY,) if label == "SeizuRemediation" else ()),
    )
    for label, spec in NODE_SPECS.items()
}

DELETE: dict[str, str] = {
    label: f"MATCH {_match('n', label, spec.key)} DETACH DELETE n" for label, spec in NODE_SPECS.items()
}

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

#: ``{prop}`` is one of the label's link properties, each of which has a
#: ``(deployment_id, prop)`` index, so this reads one parent's children only.
LIST_SYNCED_BY_TEMPLATE = """
MATCH (n:{label} {{deployment_id: $deployment_id, {{prop}}: $value}})
WHERE n.seizu_dataset = $dataset
RETURN n.{key} AS id, n.seizu_content_hash AS content_hash
"""


def _stale_link_repair(spec: NodeSpec, link: Link) -> str:
    target_key = NODE_SPECS[link.target].key
    return f"""
MATCH {_match("n", spec.label)}-[e:{link.rel}]->(t:{link.target})
WHERE n.{link.prop} IS NULL OR n.{link.prop} <> t.{target_key} OR t.deployment_id <> $deployment_id
WITH e LIMIT $limit
DELETE e
RETURN count(*) AS changed
"""


def _missing_link_repair(spec: NodeSpec, link: Link) -> str:
    target_key = NODE_SPECS[link.target].key
    return f"""
MATCH {_match("n", spec.label)}
WHERE n.{link.prop} IS NOT NULL
MATCH {_match("t", link.target, target_key, f"n.{link.prop}")}
WHERE NOT EXISTS {{ (n)-[:{link.rel}]->(t) }}
WITH n, t LIMIT $limit
MERGE (n)-[:{link.rel}]->(t)
RETURN count(*) AS changed
"""


def _missing_resource_repair(spec: NodeSpec) -> str:
    return f"""
MATCH (i:SeizuInstance {{deployment_id: $deployment_id}})
MATCH {_match("n", spec.label)}
WHERE NOT EXISTS {{ (i)-[:SEIZU_RESOURCE]->(n) }}
WITH i, n LIMIT $limit
MERGE (i)-[:SEIZU_RESOURCE]->(n)
RETURN count(*) AS changed
"""


#: Cartography replaces a node it re-syncs, which takes the edge to it along,
#: and can change one in place, which leaves an edge it no longer justifies.
#: These delete edges the rules no longer allow, then put back what the
#: remediation still names. They run on every reconcile, so they repair the
#: graph whether or not the remediation itself changed.
ONTOLOGY_LINK_REPAIRS: tuple[str, ...] = (
    """
MATCH (m:SeizuRemediation {deployment_id: $deployment_id})-[e:SEIZU_CHANGES]->(repo)
WHERE m.repository_url IS NULL OR NOT repo:CodeRepository OR repo._ont_url IS NULL
   OR repo._ont_url <> m.repository_url
WITH e LIMIT $limit
DELETE e
RETURN count(*) AS changed
""",
    f"""
MATCH (m:SeizuRemediation {{deployment_id: $deployment_id}})-[e:SEIZU_ADDRESSES]->(c)
WHERE NOT c:CVE OR NOT coalesce(c._ont_cve_id IN m.cve_ids, false)
   OR NOT ({ADDRESSES_FINDING})
WITH e LIMIT $limit
DELETE e
RETURN count(*) AS changed
""",
    """
MATCH (m:SeizuRemediation {deployment_id: $deployment_id})
WHERE m.repository_url IS NOT NULL
MATCH (repo:CodeRepository {_ont_url: m.repository_url})
WHERE NOT EXISTS { (m)-[:SEIZU_CHANGES]->(repo) }
WITH m, repo LIMIT $limit
MERGE (m)-[:SEIZU_CHANGES]->(repo)
RETURN count(*) AS changed
""",
    f"""
MATCH (m:SeizuRemediation {{deployment_id: $deployment_id}})
UNWIND coalesce(m.cve_ids, []) AS cve_id
MATCH (c:CVE {{_ont_cve_id: cve_id}})
WHERE NOT EXISTS {{ (m)-[:SEIZU_ADDRESSES]->(c) }}
  AND {ADDRESSES_FINDING}
WITH m, c LIMIT $limit
MERGE (m)-[:SEIZU_ADDRESSES]->(c)
RETURN count(*) AS changed
""",
)

#: Repairs of the edges, each derived from node properties: delete what the
#: properties no longer name, create what they name but is missing. Each returns
#: how many edges it changed, at most ``$limit``, and touches nothing when the
#: graph is consistent. Every one stays inside this installation's nodes.
#: The repairs by the label of the node each edge starts from, which is the
#: dataset that reconciles them: deletes, then inserts, then the instance edge.
REPAIRS: dict[str, tuple[str, ...]] = {
    label: (
        *(_stale_link_repair(spec, link) for link in spec.links),
        *(_missing_link_repair(spec, link) for link in spec.links),
        _missing_resource_repair(spec),
        *(ONTOLOGY_LINK_REPAIRS if label == "SeizuRemediation" else ()),
    )
    for label, spec in NODE_SPECS.items()
}

REPAIR_LINK_STATEMENTS: tuple[str, ...] = tuple(s for statements in REPAIRS.values() for s in statements)

_PURGE_BATCH_SIZE = 1000
_LABEL = re.compile(r"^Seizu[A-Za-z]+$")


def _labelled(template: str, label: str) -> str:
    # Labels cannot be parameters, so this is the one interpolation into Cypher
    # at call time; only a label graph sync owns may reach it.
    if label not in ALL_LABELS or label not in KEY_PROPERTIES or not _LABEL.match(label):
        raise ValueError(f"not a graph sync label: {label!r}")
    return template.format(label=label, key=KEY_PROPERTIES[label])


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


def _scope(**params: Any) -> dict[str, Any]:
    """``params`` plus this installation's id, which every statement matches on."""
    return {"deployment_id": deployment_id(), **params}


async def ensure_schema() -> None:
    """Create graph sync's constraints and indexes; idempotent.

    Skipped when ``GRAPH_SYNC_MANAGE_SCHEMA`` is off, for deployments that give
    graph sync no schema privilege and create these with another identity.
    """
    if not settings.GRAPH_SYNC_MANAGE_SCHEMA:
        return
    for statement in schema_statements(graph_engine.configured_engine()):
        # One transaction each: Neo4j refuses schema changes mixed with others.
        await neo4j_client.run_write([(statement, {})])


async def upsert_instance() -> None:
    """Create or refresh this installation's ``SeizuInstance`` node."""
    params = _scope(public_url=settings.SEIZU_PUBLIC_URL or None, synced_at=_now())
    await neo4j_client.run_write([(UPSERT_INSTANCE, params)])


async def delete_instance_if_empty() -> None:
    """Remove this installation's node once no synced node hangs from it."""
    await neo4j_client.run_write([(DELETE_INSTANCE_IF_EMPTY, _scope())])


async def upsert(projection: NodeProjection) -> None:
    """Write one node and every edge it takes part in, in one transaction."""
    if projection.label not in NODE_SPECS:
        raise ValueError(f"not a graph sync label: {projection.label!r}")
    link = _scope(id=projection.node_id, synced_at=_now())
    # SET n = $props replaces every property, so the key's half carried by the
    # installation must be in it too.
    upsert_params = {**link, "props": {**projection.props, "deployment_id": link["deployment_id"]}}
    await neo4j_client.run_write(
        [(UPSERT[projection.label], upsert_params), *((s, link) for s in LINKS[projection.label])]
    )


async def delete(label: str, node_id: str) -> None:
    if label not in NODE_SPECS:
        raise ValueError(f"not a graph sync label: {label!r}")
    await neo4j_client.run_write([(DELETE[label], _scope(id=node_id))])


async def list_synced(label: str, dataset: str) -> dict[str, str | None]:
    """``{key: content_hash}`` for every node of ``label`` this installation's dataset wrote."""
    records = await neo4j_client.run_read(_labelled(LIST_SYNCED_TEMPLATE, label), _scope(dataset=dataset))
    return {record["id"]: record["content_hash"] for record in records if record["id"] is not None}


async def list_synced_by(label: str, dataset: str, prop: str, value: str) -> dict[str, str | None]:
    """``{key: content_hash}`` for this dataset's nodes of ``label`` whose link property ``prop`` is ``value``.

    ``prop`` must be one of the label's link properties, which are indexed.
    """
    spec = NODE_SPECS.get(label)
    if spec is None or prop not in {link.prop for link in spec.links}:
        raise ValueError(f"not a link property of {label!r}: {prop!r}")
    statement = _labelled(LIST_SYNCED_BY_TEMPLATE, label).replace("{prop}", prop)
    records = await neo4j_client.run_read(statement, _scope(dataset=dataset, value=value))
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


async def repair_links(labels: Iterable[str]) -> int:
    """Make the edges from this installation's nodes of ``labels`` match the properties they derive from.

    Each edge is repaired with the label it starts from, so repairing every
    dataset's labels once repairs every edge once.
    """
    wanted = list(labels)
    unknown = [label for label in wanted if label not in REPAIRS]
    if unknown:
        raise ValueError(f"not a graph sync label: {unknown!r}")
    return sum(
        [
            await _changed_in_batches(statement, _scope(), _PURGE_BATCH_SIZE)
            for label in wanted
            for statement in REPAIRS[label]
        ]
    )
