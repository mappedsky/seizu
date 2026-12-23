"""Graph sync's Cypher never deletes or links anything it does not own."""

import re
from unittest.mock import AsyncMock, patch

import neo4j.exceptions
import pytest

from reporting.services.graph_engine import GraphEngine
from reporting.services.graph_sync import graph
from reporting.services.graph_sync.datasets import DATASETS, all_datasets
from reporting.temporal_workflows import plugin_loader
from reporting.workflow_plugins import API_VERSION, GraphSyncDataset, GraphSyncLink, WorkflowPlugin


async def _read(keys):
    return []


#: Every test here also covers what graph sync generates for a workflow plugin's dataset.
_DATASET = GraphSyncDataset(
    name="targets",
    title="Targets",
    description="Targets.",
    label="SeizuExampleTarget",
    key="digest",
    properties=("digest", "name"),
    synced=("Digest and name",),
    never_synced=(),
    read=_read,
    links=(GraphSyncLink("SEIZU_TARGETED", "digest", "Image", "_ont_digest"),),
)
_PLUGIN = WorkflowPlugin(name="example", api_version=API_VERSION, workflows=[], graph_sync_datasets=[_DATASET])


@pytest.fixture(autouse=True)
def _plugin(mocker):
    mocker.patch.object(plugin_loader, "workflow_plugins", return_value=(_PLUGIN,))


with patch.object(plugin_loader, "workflow_plugins", return_value=(_PLUGIN,)):
    _GENERATED = graph.statements()
    _SCHEMA = graph.schema_statements(GraphEngine.NEO4J)
_ONTOLOGY_LABELS = graph.ONTOLOGY_LABELS | {"Image"}
_REPAIRS = [s for statements in _GENERATED.repairs.values() for s in statements]

#: What the bundled Trivy plugin's dataset writes and links to.
_TRIVY_LABELS = {"SeizuTrivyImageScan"}
_TRIVY_RELATIONSHIPS = {"SEIZU_SCANNED"}
_CORE = graph.generate(tuple(graph.NODE_SPECS.values()))


def _cypher_constants() -> dict[str, str]:
    """Every Cypher statement graph.py defines or generates, named for the failure message."""
    found: dict[str, str] = {}
    constants = {name: value for name, value in vars(graph).items() if name.isupper()}
    for name, value in (constants | vars(_GENERATED)).items():
        values: dict[str, str] = {}
        if isinstance(value, str):
            values = {name: value}
        elif isinstance(value, tuple):
            values = {f"{name}[{i}]": v for i, v in enumerate(value) if isinstance(v, str)}
        elif isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, str):
                    values[f"{name}[{key}]"] = item
                elif isinstance(item, tuple):
                    values.update({f"{name}[{key}][{i}]": v for i, v in enumerate(item) if isinstance(v, str)})
        found.update({key: v for key, v in values.items() if "MATCH" in v or "MERGE" in v})
    return found


_STATEMENTS = _cypher_constants()
_NODE_LABELS = re.compile(r"\(\s*\w*\s*:\s*([A-Za-z|]+)")
_REL_TYPES = re.compile(r"\[\s*\w*\s*:\s*([A-Z_|]+)")


def test_the_statements_were_found():
    for label in _GENERATED.specs:
        assert {f"upsert[{label}]", f"delete[{label}]"} <= set(_STATEMENTS), label
    assert {"PURGE_BATCH_TEMPLATE", "UPSERT_INSTANCE", "DELETE_INSTANCE_IF_EMPTY"} <= set(_STATEMENTS)
    links = sum(len(spec.links) + len(spec.ontology_links) for spec in _GENERATED.specs.values())
    # A stale and a missing repair per link, an instance repair per label, and the ontology repairs.
    expected = 2 * links + len(_GENERATED.specs) + len(graph.ONTOLOGY_LINK_REPAIRS)
    assert sum(name.startswith("repairs[") for name in _STATEMENTS) == expected


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_every_label_a_statement_names_is_a_seizu_label(name):
    """Cartography owns every other label; graph sync must never match one."""
    statement = _STATEMENTS[name].replace("{label}", "SeizuReport")
    labels = {label for group in _NODE_LABELS.findall(statement) for label in group.split("|")}
    assert labels, name
    allowed = _GENERATED.owned_labels | _ONTOLOGY_LABELS
    assert labels <= allowed, (name, labels - allowed)


_ONTOLOGY_VARS = re.compile(r"\(\s*(\w+)\s*:\s*(" + "|".join(sorted(_ONTOLOGY_LABELS)) + r")\b")


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_a_cartography_node_is_only_ever_matched(name):
    """Graph sync never creates, changes or deletes a node it does not own."""
    statement = _STATEMENTS[name]
    for var, label in _ONTOLOGY_VARS.findall(statement):
        assert not re.search(rf"\b(SET|REMOVE|DELETE)\s+{var}\b", statement), (name, var)
        assert not re.search(rf"MERGE\s*\(\s*{var}\s*:", statement), (name, var)
        assert not re.search(rf"\bSET\b[^\n]*\b{var}\b", statement), (name, var)
        assert re.search(rf"MATCH\s*\(\s*{var}\s*:\s*{label}\b", statement) or var in ("own", "other"), (name, var)


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_every_relationship_type_is_seizu_prefixed(name):
    """No cartography cleanup job matches a SEIZU_ relationship type."""
    # The shared rule only reads, and follows cartography's findings to their repositories.
    statement = _STATEMENTS[name].replace(graph.ADDRESSES_FINDING, "")
    types = {t for group in _REL_TYPES.findall(statement) for t in group.split("|")}
    assert all(t.startswith("SEIZU_") for t in types), (name, types)


def test_schema_statements_only_touch_seizu_labels():
    for statement in _SCHEMA:
        if statement.startswith("CALL db.createRelationshipType("):
            continue
        labels = {label for group in _NODE_LABELS.findall(statement) for label in group.split("|")}
        assert labels and labels <= _GENERATED.owned_labels, statement


def test_every_relationship_type_written_is_created_with_the_schema():
    """Enterprise refuses the first write of a relationship type it has never seen (WF-022)."""
    written = {t for s in _STATEMENTS.values() for t in re.findall(r"\[\w*:(SEIZU_\w+)", s)}
    assert written == _GENERATED.relationship_types
    created = {
        m.group(1) for s in _SCHEMA if (m := re.fullmatch(r"CALL db\.createRelationshipType\('(SEIZU_[A-Z_]+)'\)", s))
    }
    assert created == _GENERATED.relationship_types
    # After the constraints and indexes, each its own statement.
    calls = [s.startswith("CALL ") for s in _SCHEMA]
    assert calls == sorted(calls)


def test_the_documented_grants_cover_every_label_and_relationship_type():
    """The install guide's role is what was verified against Neo4j Enterprise; it must not fall behind."""
    from pathlib import Path

    guide = (Path(__file__).parents[5] / "docs/root/install/graph-sync.md").read_text()
    block = guide.split("<!-- graph-sync-grants: start -->")[1].split("<!-- graph-sync-grants: end -->")[0]
    grants = [line for line in block.splitlines() if line.startswith("GRANT ")]
    for verb in ("MATCH {*}", "CREATE", "DELETE", "SET PROPERTY {*}"):
        nodes = next(g for g in grants if g.startswith(f"GRANT {verb} ON GRAPH neo4j NODES Seizu"))
        assert set(re.findall(r"Seizu\w+", nodes)) == _CORE.owned_labels | _TRIVY_LABELS, verb
    for verb in ("MATCH {*}", "CREATE", "DELETE"):
        rels = next(g for g in grants if g.startswith(f"GRANT {verb} ON GRAPH neo4j RELATIONSHIPS SEIZU_"))
        assert set(re.findall(r"SEIZU_\w+", rels)) == _CORE.relationship_types | _TRIVY_RELATIONSHIPS, verb
    # The findings between a CVE and a repository have labels and relationship types of their own.
    assert "GRANT TRAVERSE ON GRAPH neo4j NODES * TO seizu_graph_sync;" in grants
    assert "GRANT TRAVERSE ON GRAPH neo4j RELATIONSHIPS * TO seizu_graph_sync;" in grants
    assert "GRANT NAME MANAGEMENT ON DATABASE neo4j TO seizu_graph_sync;" in grants


def test_arcadedb_schema_is_the_constraints_and_indexes_alone():
    """ArcadeDB has no db.createRelationshipType and needs none (GE-004)."""
    arcadedb = graph.schema_statements(GraphEngine.ARCADEDB)
    assert arcadedb == _GENERATED.constraints_and_indexes
    assert not any(s.startswith("CALL ") for s in arcadedb)


async def test_ensure_schema_follows_the_engine(mocker):
    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    mocker.patch("reporting.settings.GRAPH_DB_ENGINE", "arcadedb")
    await graph.ensure_schema()
    sent = [call.args[0][0][0] for call in run_write.await_args_list]
    assert sent == list(_GENERATED.constraints_and_indexes)


async def test_only_an_error_in_seizus_own_schema_stops_a_pass(mocker):
    failing = "seizu_exampletarget_key"
    sent = []

    async def run_write(statements):
        sent.append(statements[0][0])
        if failing in sent[-1]:
            raise neo4j.exceptions.ClientError("duplicate values")

    mocker.patch.object(graph.neo4j_client, "run_write", side_effect=run_write)
    mocker.patch("reporting.settings.GRAPH_DB_ENGINE", "neo4j")
    await graph.ensure_schema()
    assert sent == list(_SCHEMA)
    failing = "seizu_report_key"
    with pytest.raises(neo4j.exceptions.ClientError):
        await graph.ensure_schema()


def test_the_schema_command_prints_the_engine_it_is_asked_for(capsys, mocker):
    from reporting.commands import graph_sync_schema

    mocker.patch("reporting.settings.GRAPH_DB_ENGINE", "arcadedb")
    graph_sync_schema.main([])
    assert "createRelationshipType" not in capsys.readouterr().out
    graph_sync_schema.main(["--engine", "neo4j"])
    assert capsys.readouterr().out.count("CALL db.createRelationshipType(") == len(_GENERATED.relationship_types)


def test_the_dev_arcadedb_groups_hold_graph_sync_to_its_own_types():
    """ArcadeDB's counterpart of the documented Neo4j role, as far as ArcadeDB can express it (GE-005).

    Graph sync may delete only its own types. It may create and update every
    type: linking to a cartography node writes that node's edge list, and
    cartography's multi-label nodes each have a type of their own.
    """
    import json
    from pathlib import Path

    path = Path(__file__).parents[5] / ".config/dev/arcadedb/server-groups.json"
    groups = json.loads(path.read_text())["databases"]["neo4j"]["groups"]
    crud = {"createRecord", "readRecord", "updateRecord", "deleteRecord"}

    graph_sync = groups["graph_sync"]["types"]
    owned = {name for name, grant in graph_sync.items() if set(grant["access"]) == crud}
    assert owned == _CORE.owned_labels | _CORE.relationship_types | _TRIVY_LABELS | _TRIVY_RELATIONSHIPS
    assert set(graph_sync["*"]["access"]) == crud - {"deleteRecord"}
    assert set(graph_sync) == owned | {"*"}
    assert groups["graph_sync"]["access"] == ["updateSchema"]

    assert groups["reader"]["types"] == {"*": {"access": ["readRecord"]}}
    assert groups["reader"]["access"] == []
    assert groups["*"]["types"] == {"*": {"access": []}}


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


@pytest.mark.parametrize("label", sorted(_GENERATED.specs))
async def test_an_upsert_and_its_links_are_one_transaction(mocker, label):
    from reporting.services.graph_sync.projection import NodeProjection

    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    await graph.upsert(NodeProjection(label=label, node_id="x1", props={_GENERATED.specs[label].key: "x1"}))
    assert run_write.await_count == 1
    statements = [s for s, _ in run_write.await_args.args[0]]
    assert statements == [_GENERATED.upsert[label], *_GENERATED.links[label]]


def test_a_node_is_linked_both_ways_whichever_is_written_first():
    """Each link is set from its source's upsert and from its target's."""
    for label, spec in graph.NODE_SPECS.items():
        for link in spec.links:
            assert any(f"[:{link.rel}]" in s and f"(n:{label}" in s for s in _GENERATED.links[label]), (label, link)
            assert any(f"[:{link.rel}]" in s and f"(t:{link.target}" in s for s in _GENERATED.links[link.target]), (
                label,
                link,
            )


async def test_an_unknown_label_is_refused_before_any_write(mocker):
    from reporting.services.graph_sync.projection import NodeProjection

    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    with pytest.raises(ValueError):
        await graph.upsert(NodeProjection(label="GitHubRepository", node_id="x", props={}))
    with pytest.raises(ValueError):
        await graph.delete("CVE", "x")
    run_write.assert_not_awaited()


async def test_repair_links_runs_each_repair_until_a_short_batch(mocker):
    batches = {statement: [1000, 2] if i == 3 else [0] for i, statement in enumerate(_REPAIRS)}

    mocker.patch("reporting.settings.SEIZU_DEPLOYMENT_ID", "prod")

    async def run_write(statements):
        ((statement, params),) = statements
        assert params == {"deployment_id": "prod", "limit": 1000}
        return [[{"changed": batches[statement].pop(0)}]]

    mocker.patch.object(graph.neo4j_client, "run_write", side_effect=run_write)
    assert await graph.repair_links(_GENERATED.specs) == 1002
    assert all(not remaining for remaining in batches.values())


def test_every_repair_belongs_to_exactly_one_label():
    """Repairing every dataset's labels once repairs every edge once."""
    # Every label's repairs run when some dataset reconciles.
    assert {label for d in all_datasets().values() for label in d.labels} == set(_GENERATED.repairs)
    assert len(set(_REPAIRS)) == len(_REPAIRS)
    for label, statements in _GENERATED.repairs.items():
        for statement in statements:
            # Each repair starts from a node of its own label.
            assert re.search(rf"MATCH \((n|m):{label} \{{", statement), (label, statement)
    assert set(graph.ONTOLOGY_LINK_REPAIRS) <= set(_GENERATED.repairs["SeizuRemediation"])


async def test_repair_links_runs_only_the_named_labels_repairs(mocker):
    run_write = mocker.patch.object(graph.neo4j_client, "run_write", return_value=[[{"changed": 0}]])
    assert await graph.repair_links(["SeizuReport"]) == 0
    ran = [call.args[0][0][0] for call in run_write.await_args_list]
    assert ran == list(_GENERATED.repairs["SeizuReport"])
    assert not set(ran) & set(graph.ONTOLOGY_LINK_REPAIRS)


async def test_repair_links_refuses_an_unknown_label_before_any_write(mocker):
    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    with pytest.raises(ValueError):
        await graph.repair_links(["SeizuReport", "CVE"])
    run_write.assert_not_awaited()


async def test_schema_is_left_alone_when_not_managed(mocker):
    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    mocker.patch("reporting.settings.GRAPH_SYNC_MANAGE_SCHEMA", False)
    await graph.ensure_schema()
    run_write.assert_not_awaited()


def test_nodes_are_keyed_by_named_ids_never_a_bare_id():
    # A bare `id` property reads as Neo4j's own element id in every graph tool.
    for statement in [*_STATEMENTS.values(), *_SCHEMA]:
        assert not re.search(r"\{id:|\.id\b", statement), statement


@pytest.mark.parametrize("name", sorted(_STATEMENTS))
def test_every_statement_stays_inside_this_installation(name):
    """Installations sharing a graph never read, link or delete each other's nodes."""
    assert "$deployment_id" in _STATEMENTS[name], name


@pytest.mark.parametrize("label", sorted(_GENERATED.specs))
def test_every_upserted_node_hangs_from_the_instance(label):
    statement = _GENERATED.upsert[label]
    assert "MERGE (i:SeizuInstance {deployment_id: $deployment_id})" in statement
    assert "MERGE (i)-[:SEIZU_RESOURCE]->" in statement


def test_every_key_includes_the_installation():
    for label, spec in _GENERATED.specs.items():
        assert any(f"(n:{label}) REQUIRE (n.deployment_id, n.{spec.key}) IS UNIQUE" in s for s in _SCHEMA), label


async def test_an_upsert_writes_the_installation_into_the_node(mocker):
    from reporting.services.graph_sync.projection import NodeProjection

    mocker.patch("reporting.settings.SEIZU_DEPLOYMENT_ID", "prod")
    run_write = mocker.patch.object(graph.neo4j_client, "run_write")
    await graph.upsert(NodeProjection(label="SeizuSpace", node_id="s1", props={"space_id": "s1"}))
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


_DEPRECATED_FEED = "NOT (labels(c) = ['CVE'] AND c._module_name = 'cartography:cve')"


_ADDRESSES = {name: s for name, s in _STATEMENTS.items() if "SEIZU_ADDRESSES]->(c" in s}


@pytest.mark.parametrize("name", sorted(_ADDRESSES))
def test_every_statement_about_addressed_findings_applies_the_same_rules(name):
    """The link, its repair and its stale-edge repair cannot drift apart (WF-021)."""
    assert graph.ADDRESSES_FINDING in _ADDRESSES[name], name


def test_the_shared_rules_exclude_deprecated_feed_nodes_and_other_repositories():
    """Cartography deletes a plain cartography:cve node only while nothing else links to it."""
    assert _DEPRECATED_FEED in graph.ADDRESSES_FINDING
    for pattern in ("(c)--({}:CodeRepository)", "(c)<-[:HAS_VULNERABILITY]-()--({}:CodeRepository)"):
        assert f"{pattern.format('other')} WHERE other._ont_url <> m.repository_url" in graph.ADDRESSES_FINDING
        # A CVE several repositories report is addressed by a fix in any of them.
        assert f"{pattern.format('own')} WHERE own._ont_url = m.repository_url" in graph.ADDRESSES_FINDING


def test_the_addressed_finding_statements_were_found():
    # The link, the missing-edge repair and the stale-edge repair, each reachable under more than one name.
    assert len(set(_ADDRESSES.values())) == 3


def test_ontology_edges_the_rules_no_longer_allow_are_repaired_away():
    """An edge whose finding or repository changed in place is deleted, not left behind."""
    stale = [s for s in graph.ONTOLOGY_LINK_REPAIRS if "DELETE e" in s]
    assert len(stale) == 2
    changes, addresses = sorted(stale, key=lambda s: "SEIZU_ADDRESSES" in s)
    assert "repo._ont_url <> m.repository_url" in changes
    assert "NOT coalesce(c._ont_cve_id IN m.cve_ids, false)" in addresses
    assert f"NOT ({graph.ADDRESSES_FINDING})" in addresses
    # Deletes run before the inserts, so one pass ends consistent.
    order = [("DELETE e" in s) for s in graph.ONTOLOGY_LINK_REPAIRS]
    assert order == sorted(order, reverse=True)


async def test_listing_by_link_property_reads_one_parents_children_on_its_index():
    with patch.object(
        graph.neo4j_client, "run_read", AsyncMock(return_value=[{"id": "p1/a", "content_hash": "h"}])
    ) as run:
        assert await graph.list_synced_by("SeizuSkill", "skills", "plugin_id", "p1") == {"p1/a": "h"}
    statement, parameters = run.await_args.args
    assert "(n:SeizuSkill {deployment_id: $deployment_id, plugin_id: $value})" in statement
    assert "{prop}" not in statement
    assert parameters["value"] == "p1" and parameters["dataset"] == "skills"
    assert any("seizu_skill_in_plugin" in s and "n.plugin_id" in s for s in _SCHEMA)


@pytest.mark.parametrize(("label", "prop"), [("SeizuSkill", "name"), ("SeizuPlugin", "plugin_id"), ("Other", "x")])
async def test_listing_by_anything_but_a_link_property_is_refused(label, prop):
    with patch.object(graph.neo4j_client, "run_read", AsyncMock()) as run, pytest.raises(ValueError):
        await graph.list_synced_by(label, "skills", prop, "v")
    run.assert_not_awaited()


def test_a_plugins_links_to_the_ontology_are_replaced_and_repaired():
    (link,) = _GENERATED.links["SeizuExampleTarget"]
    assert "OPTIONAL MATCH (n)-[old:SEIZU_TARGETED]->()" in link
    assert "MATCH (t:Image {_ont_digest: n.digest})" in link
    stale, missing, _ = _GENERATED.repairs["SeizuExampleTarget"]
    assert "NOT t:Image" in stale and "t._ont_digest <> n.digest" in stale
    assert "NOT EXISTS { (n)-[:SEIZU_TARGETED]->(t) }" in missing


def test_an_unsafe_name_never_reaches_a_statement():
    with pytest.raises(ValueError, match="not safe"):
        graph.generate((graph.NodeSpec("SeizuX) DETACH DELETE (n", "key"),))
    with pytest.raises(ValueError, match="not safe"):
        graph.generate((graph.NodeSpec("SeizuX", "key\n"),))


def test_the_bundled_plugins_labels_are_the_documented_ones(monkeypatch, mocker):
    """The grants and the dev ArcadeDB groups name what the installed plugins write."""
    mocker.stopall()
    monkeypatch.setattr(plugin_loader, "ENTRY_POINT_GROUP", "seizu.workflow_plugins")
    plugin_loader.workflow_plugins.cache_clear()
    installed = graph.statements()
    assert installed.owned_labels <= _CORE.owned_labels | _TRIVY_LABELS
    assert installed.relationship_types <= _CORE.relationship_types | _TRIVY_RELATIONSHIPS
