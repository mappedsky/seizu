"""Graph sync's Cypher never deletes or links anything it does not own."""

import re

import pytest

from reporting.services.graph_sync import graph
from reporting.services.graph_sync.datasets import ALL_LABELS, DATASETS

_STATEMENTS = {
    name: value
    for name, value in vars(graph).items()
    if name.isupper() and isinstance(value, str) and ("MATCH" in value or "MERGE" in value)
}
_NODE_LABELS = re.compile(r"\(\s*\w*\s*:\s*([A-Za-z|]+)")
_REL_TYPES = re.compile(r"\[\s*\w*\s*:\s*([A-Z_|]+)")


def test_the_statements_were_found():
    assert {"DELETE_REPORT", "DELETE_SPACE", "DELETE_SUBSPACE", "PURGE_BATCH_TEMPLATE"} <= set(_STATEMENTS)


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_every_label_a_statement_names_is_a_seizu_label(name):
    """Cartography owns every other label; graph sync must never match one."""
    statement = _STATEMENTS[name].replace("{label}", "SeizuReport")
    labels = {label for group in _NODE_LABELS.findall(statement) for label in group.split("|")}
    assert labels, name
    assert labels <= ALL_LABELS, (name, labels - ALL_LABELS)


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_every_relationship_type_is_seizu_prefixed(name):
    """No cartography cleanup job matches a SEIZU_ relationship type."""
    types = {t for group in _REL_TYPES.findall(_STATEMENTS[name]) for t in group.split("|")}
    assert all(t.startswith("SEIZU_") for t in types), (name, types)


def test_schema_statements_only_touch_seizu_labels():
    for statement in graph.SCHEMA_STATEMENTS:
        labels = {label for group in _NODE_LABELS.findall(statement) for label in group.split("|")}
        assert labels and labels <= ALL_LABELS, statement


def test_every_dataset_label_is_seizu_prefixed():
    for definition in DATASETS.values():
        assert all(label.startswith("Seizu") for label in definition.labels)


@pytest.mark.parametrize("label", ["CVE", "GitHubRepository", "SeizuReport) DETACH DELETE (x", "Seizu"])
def test_the_only_interpolation_refuses_anything_but_an_owned_label(label):
    with pytest.raises(ValueError):
        graph._labelled(graph.PURGE_BATCH_TEMPLATE, label)


async def test_purge_deletes_in_batches_until_a_short_one(mocker):
    run_write = mocker.patch.object(
        graph.reporting_neo4j,
        "run_write",
        side_effect=[[[{"deleted": 1000}]], [[{"deleted": 3}]]],
    )
    assert await graph.purge("SeizuReport", "reports") == 1003
    assert run_write.await_count == 2
    statement, params = run_write.await_args.args[0][0]
    assert "MATCH (n:SeizuReport)" in statement
    assert params["dataset"] == "reports"


async def test_a_report_upsert_is_one_transaction(mocker):
    from reporting.services.graph_sync.projection import NodeProjection

    run_write = mocker.patch.object(graph.reporting_neo4j, "run_write")
    await graph.upsert_report(NodeProjection(node_id="r1", props={"id": "r1"}))
    assert run_write.await_count == 1
    statements = [s for s, _ in run_write.await_args.args[0]]
    assert statements == [graph.UPSERT_REPORT, graph.LINK_REPORT_TO_SPACES]
