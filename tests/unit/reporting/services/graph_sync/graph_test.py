"""Graph sync's Cypher never deletes or links anything it does not own."""

import re

import pytest

from reporting.services.graph_sync import graph
from reporting.services.graph_sync.datasets import ALL_LABELS, DATASETS


def _cypher_constants() -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in vars(graph).items():
        if not name.isupper() or name == "SCHEMA_STATEMENTS":
            continue
        values = {name: value} if isinstance(value, str) else {}
        if isinstance(value, tuple):
            values = {f"{name}[{i}]": v for i, v in enumerate(value) if isinstance(v, str)}
        found.update({key: v for key, v in values.items() if "MATCH" in v or "MERGE" in v})
    return found


_STATEMENTS = _cypher_constants()
_NODE_LABELS = re.compile(r"\(\s*\w*\s*:\s*([A-Za-z|]+)")
_REL_TYPES = re.compile(r"\[\s*\w*\s*:\s*([A-Z_|]+)")


def test_the_statements_were_found():
    assert {"DELETE_REPORT", "DELETE_SPACE", "DELETE_SUBSPACE", "PURGE_BATCH_TEMPLATE"} <= set(_STATEMENTS)
    assert sum(name.startswith("REPAIR_LINK_STATEMENTS[") for name in _STATEMENTS) == 9
    assert {"UPSERT_INSTANCE", "DELETE_INSTANCE_IF_EMPTY"} <= set(_STATEMENTS)


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_every_label_a_statement_names_is_a_seizu_label(name):
    """Cartography owns every other label; graph sync must never match one."""
    statement = _STATEMENTS[name].replace("{label}", "SeizuReport")
    labels = {label for group in _NODE_LABELS.findall(statement) for label in group.split("|")}
    assert labels, name
    assert labels <= graph.OWNED_LABELS, (name, labels - graph.OWNED_LABELS)


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_every_relationship_type_is_seizu_prefixed(name):
    """No cartography cleanup job matches a SEIZU_ relationship type."""
    types = {t for group in _REL_TYPES.findall(_STATEMENTS[name]) for t in group.split("|")}
    assert all(t.startswith("SEIZU_") for t in types), (name, types)


def test_schema_statements_only_touch_seizu_labels():
    for statement in graph.SCHEMA_STATEMENTS:
        labels = {label for group in _NODE_LABELS.findall(statement) for label in group.split("|")}
        assert labels and labels <= graph.OWNED_LABELS, statement


def test_every_dataset_label_is_seizu_prefixed():
    for definition in DATASETS.values():
        assert all(label.startswith("Seizu") for label in definition.labels)


@pytest.mark.parametrize(
    "label", ["CVE", "GitHubRepository", "SeizuReport) DETACH DELETE (x", "Seizu", "SeizuInstance"]
)
def test_the_only_interpolation_refuses_anything_but_an_owned_label(label):
    with pytest.raises(ValueError):
        graph._labelled(graph.PURGE_BATCH_TEMPLATE, label)


async def test_purge_deletes_in_batches_until_a_short_one(mocker):
    run_write = mocker.patch.object(
        graph.neo4j_client,
        "run_write",
        side_effect=[[[{"changed": 1000}]], [[{"changed": 3}]]],
    )
    mocker.patch("reporting.settings.SEIZU_DEPLOYMENT_ID", "prod")
    assert await graph.purge("SeizuReport", "reports") == 1003
    assert run_write.await_count == 2
    statement, params = run_write.await_args.args[0][0]
    assert "MATCH (n:SeizuReport {deployment_id: $deployment_id})" in statement
    assert params["dataset"] == "reports" and params["deployment_id"] == "prod"


async def test_a_report_upsert_is_one_transaction(mocker):
    from reporting.services.graph_sync.projection import NodeProjection

    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    await graph.upsert_report(NodeProjection(node_id="r1", props={"report_id": "r1"}))
    assert run_write.await_count == 1
    statements = [s for s, _ in run_write.await_args.args[0]]
    assert statements == [graph.UPSERT_REPORT, graph.LINK_REPORT_TO_SPACES]


async def test_repair_links_runs_each_repair_until_a_short_batch(mocker):
    batches = {statement: [1000, 2] if i == 3 else [0] for i, statement in enumerate(graph.REPAIR_LINK_STATEMENTS)}

    mocker.patch("reporting.settings.SEIZU_DEPLOYMENT_ID", "prod")

    async def run_write(statements):
        ((statement, params),) = statements
        assert params == {"deployment_id": "prod", "limit": 1000}
        return [[{"changed": batches[statement].pop(0)}]]

    mocker.patch.object(graph.neo4j_client, "run_write", side_effect=run_write)
    assert await graph.repair_links() == 1002
    assert all(not remaining for remaining in batches.values())


async def test_schema_is_left_alone_when_not_managed(mocker):
    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    mocker.patch("reporting.settings.GRAPH_SYNC_MANAGE_SCHEMA", False)
    await graph.ensure_schema()
    run_write.assert_not_awaited()


def test_nodes_are_keyed_by_named_ids_never_a_bare_id():
    # A bare `id` property reads as Neo4j's own element id in every graph tool.
    statements = [v for v in vars(graph).values() if isinstance(v, str)]
    statements += [m for v in vars(graph).values() if isinstance(v, tuple) for m in v if isinstance(m, str)]
    for statement in statements:
        assert not re.search(r"\{id:|\.id\b", statement), statement
    assert set(graph.KEY_PROPERTIES) == set(ALL_LABELS)


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_every_statement_stays_inside_this_installation(name):
    """Installations sharing a graph never read, link or delete each other's nodes."""
    assert "$deployment_id" in _STATEMENTS[name], name


@pytest.mark.parametrize("name", ["UPSERT_REPORT", "UPSERT_SPACE", "UPSERT_SUBSPACE"])
def test_every_upserted_node_hangs_from_the_instance(name):
    statement = getattr(graph, name)
    assert "MERGE (i:SeizuInstance {deployment_id: $deployment_id})" in statement
    assert "MERGE (i)-[:SEIZU_RESOURCE]->" in statement


def test_every_key_includes_the_installation():
    for label, key in graph.KEY_PROPERTIES.items():
        assert any(f"(n:{label}) REQUIRE (n.deployment_id, n.{key}) IS UNIQUE" in s for s in graph.SCHEMA_STATEMENTS), (
            label
        )


async def test_an_upsert_writes_the_installation_into_the_node(mocker):
    from reporting.services.graph_sync.projection import NodeProjection

    mocker.patch("reporting.settings.SEIZU_DEPLOYMENT_ID", "prod")
    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    await graph.upsert_space(NodeProjection(node_id="s1", props={"space_id": "s1"}))
    (upsert, upsert_params), *links = run_write.await_args.args[0]
    # SET n = $props replaces every property: the key's installation half must be in it.
    assert upsert_params["props"] == {"space_id": "s1", "deployment_id": "prod"}
    assert all(params["deployment_id"] == "prod" for _, params in links)


async def test_the_instance_carries_the_public_url_when_set(mocker):
    mocker.patch("reporting.settings.SEIZU_DEPLOYMENT_ID", "")
    mocker.patch("reporting.settings.SEIZU_PUBLIC_URL", "")
    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    await graph.upsert_instance()
    ((_, params),) = run_write.await_args.args[0]
    assert params["deployment_id"] == "default" and params["public_url"] is None
