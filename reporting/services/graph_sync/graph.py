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

The statements are generated from :data:`NODE_SPECS` and the datasets of the
installed workflow plugins, from names fixed in code only: nothing a user writes
reaches the Cypher text, and a plugin writes none of its own (WF-031).
"""

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from typing import Any

import neo4j.exceptions

from reporting import settings
from reporting.services import graph_engine
from reporting.services.deployment import deployment_id
from reporting.services.graph_engine import GraphEngine
from reporting.services.graph_sync import neo4j_client
from reporting.services.graph_sync.datasets import plugin_datasets
from reporting.services.graph_sync.projection import NodeProjection

logger = logging.getLogger(__name__)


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
class OntologyLink:
    """An edge to every cartography node whose ontology property equals one of the source's."""

    rel: str
    prop: str
    #: An ontology label and its ``_ont_`` property, which are only ever matched.
    target: str
    target_prop: str


@dataclass(frozen=True)
class NodeSpec:
    label: str
    #: The property that identifies the node within its installation: the same
    #: name as the record id it copies, never ``id``, which reads as Neo4j's own.
    key: str
    links: tuple[Link, ...] = ()
    ontology_links: tuple[OntologyLink, ...] = ()


#: The nodes of Seizu's own datasets.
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


def _plugin_specs() -> tuple[NodeSpec, ...]:
    return tuple(
        NodeSpec(
            dataset.label,
            dataset.key,
            ontology_links=tuple(
                OntologyLink(link.relationship, link.property, link.label, link.label_property)
                for link in dataset.links
            ),
        )
        for dataset in plugin_datasets().values()
    )


#: The node every synced node of one installation hangs from. It belongs to no
#: dataset: an enabled reconcile creates it and a purge that leaves it with no
#: ``SEIZU_RESOURCE`` edges removes it.
INSTANCE_LABEL = "SeizuInstance"

#: The ontology labels of cartography that Seizu's own datasets link to. Like those
#: a workflow plugin links to, graph sync may only MATCH them, as the far end of a
#: SEIZU_ edge. It never creates, sets or deletes one.
ONTOLOGY_LABELS: frozenset[str] = frozenset({"CodeRepository", "CVE"})

_SAFE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _check_names(spec: NodeSpec) -> None:
    """Raise ``ValueError`` for a name that is not safe as Cypher text."""
    names = [spec.label, spec.key]
    names += [name for link in spec.links for name in (link.rel, link.prop, link.index)]
    names += [name for link in spec.ontology_links for name in (link.rel, link.prop, link.target, link.target_prop)]
    if unsafe := [name for name in names if not _SAFE_NAME.fullmatch(name)]:
        raise ValueError(f"not safe in a graph sync statement: {unsafe!r}")


def _snake(label: str) -> str:
    return label.removeprefix("Seizu").lower()


def _match(var: str, label: str, key: str | None = None, value: str = "$id") -> str:
    props = "deployment_id: $deployment_id" + (f", {key}: {value}" if key else "")
    return f"({var}:{label} {{{props}}})"


# --- Schema -----------------------------------------------------------------


def _constraints_and_indexes(specs: Iterable[NodeSpec]) -> tuple[str, ...]:
    """Every statement is idempotent."""
    specs = tuple(specs)
    return (
        "CREATE CONSTRAINT seizu_instance_key IF NOT EXISTS FOR (n:SeizuInstance) REQUIRE n.deployment_id IS UNIQUE",
        *(
            f"CREATE CONSTRAINT seizu_{_snake(spec.label)}_key IF NOT EXISTS "
            f"FOR (n:{spec.label}) REQUIRE (n.deployment_id, n.{spec.key}) IS UNIQUE"
            for spec in specs
        ),
        *(
            f"CREATE INDEX {link.index} IF NOT EXISTS FOR (n:{spec.label}) ON (n.deployment_id, n.{link.prop})"
            for spec in specs
            for link in spec.links
        ),
    )


def schema_statements(engine: GraphEngine) -> tuple[str, ...]:
    """Graph sync's schema on ``engine``: constraints and indexes, then on Neo4j the relationship types.

    Neo4j Enterprise refuses the statement that first uses a relationship type,
    even to a role granted it by name, so each type exists before graph sync
    writes one (WF-022). ArcadeDB has no procedure to create a relationship type
    and needs none: it creates the type with the first relationship written, for
    any user its group lets write that type (GE-004).
    """
    return _schema_statements(engine, statements())


def _schema_statements(engine: GraphEngine, generated: "Statements") -> tuple[str, ...]:
    if engine is GraphEngine.ARCADEDB:
        return generated.constraints_and_indexes
    return generated.constraints_and_indexes + tuple(
        f"CALL db.createRelationshipType('{rel}')" for rel in sorted(generated.relationship_types)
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


def _link_to_ontology(spec: NodeSpec, link: OntologyLink) -> str:
    """Replace the node's edges with one to each node its property now names."""
    return f"""
MATCH {_match("n", spec.label, spec.key)}
OPTIONAL MATCH (n)-[old:{link.rel}]->()
DELETE old
WITH DISTINCT n
MATCH (t:{link.target} {{{link.target_prop}: n.{link.prop}}})
MERGE (n)-[:{link.rel}]->(t)
"""


def _links(spec: NodeSpec) -> tuple[str, ...]:
    """What follows an upsert in the same transaction: its own edges, then edges from nodes that point at it."""
    return (
        *(_link_out(spec, link) for link in spec.links),
        *(
            _link_in(spec, source, link)
            for source in NODE_SPECS.values()
            for link in source.links
            if link.target == spec.label
        ),
        *(_link_to_ontology(spec, link) for link in spec.ontology_links),
        *((LINK_REMEDIATION_TO_ONTOLOGY,) if spec.label == "SeizuRemediation" else ()),
    )


# --- Whole datasets ---------------------------------------------------------

#: Label-parameterised; the label is checked against the generated specs before use,
#: and ``{key}`` is that label's key property.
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


def _stale_ontology_repair(spec: NodeSpec, link: OntologyLink) -> str:
    return f"""
MATCH {_match("n", spec.label)}-[e:{link.rel}]->(t)
WHERE n.{link.prop} IS NULL OR NOT t:{link.target} OR t.{link.target_prop} IS NULL
   OR t.{link.target_prop} <> n.{link.prop}
WITH e LIMIT $limit
DELETE e
RETURN count(*) AS changed
"""


def _missing_ontology_repair(spec: NodeSpec, link: OntologyLink) -> str:
    return f"""
MATCH {_match("n", spec.label)}
WHERE n.{link.prop} IS NOT NULL
MATCH (t:{link.target} {{{link.target_prop}: n.{link.prop}}})
WHERE NOT EXISTS {{ (n)-[:{link.rel}]->(t) }}
WITH n, t LIMIT $limit
MERGE (n)-[:{link.rel}]->(t)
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


def _repairs(spec: NodeSpec) -> tuple[str, ...]:
    """Repairs of the edges that start from the label, which its dataset's reconcile runs.

    Deletes what the node's properties no longer name, creates what they name but is
    missing, then the instance edge. Each returns how many edges it changed, at most
    ``$limit``, and touches nothing when the graph is consistent. Every one stays inside
    this installation's nodes.
    """
    return (
        *(_stale_link_repair(spec, link) for link in spec.links),
        *(_stale_ontology_repair(spec, link) for link in spec.ontology_links),
        *(_missing_link_repair(spec, link) for link in spec.links),
        *(_missing_ontology_repair(spec, link) for link in spec.ontology_links),
        _missing_resource_repair(spec),
        *(ONTOLOGY_LINK_REPAIRS if spec.label == "SeizuRemediation" else ()),
    )


# --- Everything for the installed datasets ----------------------------------


@dataclass(frozen=True)
class Statements:
    """The generated Cypher. Each dict is by label."""

    specs: dict[str, NodeSpec]
    #: Every label and relationship type graph sync writes.
    owned_labels: frozenset[str]
    relationship_types: frozenset[str]
    constraints_and_indexes: tuple[str, ...]
    upsert: dict[str, str]
    links: dict[str, tuple[str, ...]]
    delete: dict[str, str]
    repairs: dict[str, tuple[str, ...]]


@cache
def generate(specs: tuple[NodeSpec, ...]) -> Statements:
    for spec in specs:
        _check_names(spec)
    return Statements(
        specs={spec.label: spec for spec in specs},
        owned_labels=frozenset({INSTANCE_LABEL, *(spec.label for spec in specs)}),
        relationship_types=frozenset({"SEIZU_RESOURCE", "SEIZU_CHANGES", "SEIZU_ADDRESSES"})
        | {link.rel for spec in specs for link in spec.links}
        | {link.rel for spec in specs for link in spec.ontology_links},
        constraints_and_indexes=_constraints_and_indexes(specs),
        upsert={spec.label: _upsert(spec) for spec in specs},
        links={spec.label: _links(spec) for spec in specs},
        delete={spec.label: f"MATCH {_match('n', spec.label, spec.key)} DETACH DELETE n" for spec in specs},
        repairs={spec.label: _repairs(spec) for spec in specs},
    )


def statements() -> Statements:
    """The Cypher for Seizu's own datasets and the installed workflow plugins'."""
    return generate((*NODE_SPECS.values(), *_plugin_specs()))


_PURGE_BATCH_SIZE = 1000


def _labelled(template: str, label: str) -> str:
    # Labels cannot be parameters, so this is the one interpolation into Cypher
    # at call time; only a label graph sync owns may reach it.
    return template.format(label=label, key=_spec(label).key)


def _spec(label: str) -> NodeSpec:
    spec = statements().specs.get(label)
    if spec is None:
        raise ValueError(f"not a graph sync label: {label!r}")
    return spec


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


def _scope(**params: Any) -> dict[str, Any]:
    """``params`` plus this installation's id, which every statement matches on."""
    return {"deployment_id": deployment_id(), **params}


async def ensure_schema() -> None:
    """Create graph sync's constraints and indexes; idempotent.

    Skipped when ``GRAPH_SYNC_MANAGE_SCHEMA`` is off, for deployments that give
    graph sync no schema privilege and create these with another identity. An error in a
    workflow plugin's part is logged only, so that it does not stop Seizu's own datasets.
    """
    if not settings.GRAPH_SYNC_MANAGE_SCHEMA:
        return
    engine = graph_engine.configured_engine()
    own = frozenset(_schema_statements(engine, generate(tuple(NODE_SPECS.values()))))
    for statement in schema_statements(engine):
        try:
            # One transaction each: Neo4j refuses schema changes mixed with others.
            await neo4j_client.run_write([(statement, {})])
        except neo4j.exceptions.AuthError:
            raise
        except neo4j.exceptions.Neo4jError:
            if statement in own:
                raise
            logger.exception("graph sync: a workflow plugin's schema statement failed: %s", statement)


async def upsert_instance() -> None:
    """Create or refresh this installation's ``SeizuInstance`` node."""
    params = _scope(public_url=settings.SEIZU_PUBLIC_URL or None, synced_at=_now())
    await neo4j_client.run_write([(UPSERT_INSTANCE, params)])


async def delete_instance_if_empty() -> None:
    """Remove this installation's node once no synced node hangs from it."""
    await neo4j_client.run_write([(DELETE_INSTANCE_IF_EMPTY, _scope())])


async def upsert(projection: NodeProjection) -> None:
    """Write one node and every edge it takes part in, in one transaction."""
    label = _spec(projection.label).label
    generated = statements()
    link = _scope(id=projection.node_id, synced_at=_now())
    # SET n = $props replaces every property, so the key's half carried by the
    # installation must be in it too.
    upsert_params = {**link, "props": {**projection.props, "deployment_id": link["deployment_id"]}}
    await neo4j_client.run_write(
        [(generated.upsert[label], upsert_params), *((s, link) for s in generated.links[label])]
    )


async def delete(label: str, node_id: str) -> None:
    await neo4j_client.run_write([(statements().delete[_spec(label).label], _scope(id=node_id))])


async def list_synced(label: str, dataset: str) -> dict[str, str | None]:
    """``{key: content_hash}`` for every node of ``label`` this installation's dataset wrote."""
    records = await neo4j_client.run_read(_labelled(LIST_SYNCED_TEMPLATE, label), _scope(dataset=dataset))
    return {record["id"]: record["content_hash"] for record in records if record["id"] is not None}


async def list_synced_by(label: str, dataset: str, prop: str, value: str) -> dict[str, str | None]:
    """``{key: content_hash}`` for this dataset's nodes of ``label`` whose link property ``prop`` is ``value``.

    ``prop`` must be one of the label's link properties, which are indexed.
    """
    if prop not in {link.prop for link in _spec(label).links}:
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
    wanted = [_spec(label).label for label in labels]
    repairs = statements().repairs
    return sum(
        [
            await _changed_in_batches(statement, _scope(), _PURGE_BATCH_SIZE)
            for label in wanted
            for statement in repairs[label]
        ]
    )
