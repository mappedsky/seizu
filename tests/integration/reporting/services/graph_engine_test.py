"""Live tests of what Seizu does per graph engine, against the engine the stack runs.

``GRAPH_DB_ENGINE`` names it (``make neo4j_current``, ``neo4j_latest`` or
``arcadedb``). The same tests run on both engines: they hold Seizu to behaving
the same on each. The lockdown tests run on ArcadeDB only, where the dev stack
gives each service its own user; they sign in as the graph sync and cartography
identities ``make test_integration`` passes in.

Each test writes its own uniquely-tagged nodes as cartography's identity and
removes them afterwards.
"""

import os
import socket
import uuid
from collections.abc import AsyncIterator
from urllib.parse import urlparse

import neo4j
import pytest

from reporting import settings
from reporting.routes.query import _serialize_neo4j_value
from reporting.services import graph_engine, reporting_neo4j
from reporting.services.graph_engine import GraphEngine
from reporting.services.graph_sync import graph, neo4j_client
from reporting.services.graph_sync.projection import NodeProjection, project_plugin_record
from reporting.services.mcp_builtins import graph as graph_tools
from reporting.services.query_validator import validate_query
from reporting.temporal_workflows import plugin_loader
from reporting.workflow_plugins import API_VERSION, GraphSyncDataset, GraphSyncLink, WorkflowPlugin

ENGINE = graph_engine.configured_engine()
arcadedb_only = pytest.mark.skipif(ENGINE is not GraphEngine.ARCADEDB, reason="ArcadeDB's dev users only")


async def _close_drivers() -> None:
    if reporting_neo4j._ASYNC_CLIENT_CACHE is not None:
        await reporting_neo4j._ASYNC_CLIENT_CACHE.close()
    if reporting_neo4j._SYNC_CLIENT_CACHE is not None:
        reporting_neo4j._SYNC_CLIENT_CACHE.close()
    if neo4j_client._DRIVER is not None:
        await neo4j_client._DRIVER.close()
    reporting_neo4j._ASYNC_CLIENT_CACHE = None
    reporting_neo4j._SYNC_CLIENT_CACHE = None
    neo4j_client._DRIVER = None
    reporting_neo4j.reset_graph_schema_cache()
    graph_engine.reset_verification()


@pytest.fixture(autouse=True)
async def fresh_drivers(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    # Neo4j sends its plan warnings only above this severity; dev turns them off.
    monkeypatch.setattr(settings, "NEO4J_NOTIFICATIONS_MIN_SEVERITY", "WARNING")
    await _close_drivers()
    yield
    await _close_drivers()


def _auth(user_env: str, password_env: str) -> tuple[str, str] | None:
    """A writer identity from the environment; Seizu's own on Neo4j, which runs without auth in dev."""
    if ENGINE is GraphEngine.ARCADEDB and not (os.environ.get(user_env) and os.environ.get(password_env)):
        pytest.fail(f"{user_env} and {password_env} are not set: run the live tests through make, which passes them")
    user = os.environ.get(user_env) or settings.NEO4J_USER
    password = os.environ.get(password_env) or settings.NEO4J_PASSWORD
    return (user, password) if user or password else None


def _driver(auth: tuple[str, str] | None) -> neo4j.AsyncDriver:
    return neo4j.AsyncGraphDatabase.driver(settings.NEO4J_URI, auth=auth)


def _writer() -> neo4j.AsyncDriver:
    """Cartography's identity: it writes the graph Seizu reads."""
    return _driver(_auth("CARTOGRAPHY_NEO4J_USER", "CARTOGRAPHY_NEO4J_PASSWORD"))


@pytest.fixture
async def probe() -> AsyncIterator[str]:
    """A small tagged graph: two repositories, one finding affecting both, and an index."""
    run = uuid.uuid4().hex
    async with _writer() as writer:
        await writer.execute_query(
            "CREATE INDEX engine_probe_repo_id IF NOT EXISTS FOR (n:EngineProbeRepo) ON (n.probe_id)"
        )
        if ENGINE is GraphEngine.NEO4J:
            await writer.execute_query("CALL db.awaitIndexes(60)")
        await writer.execute_query(
            "CREATE (a:EngineProbeRepo {probe_run: $run, probe_id: 'a', probe_name: 'repo-a'}), "
            "(b:EngineProbeRepo {probe_run: $run, probe_id: 'b', probe_name: 'repo-b'}), "
            "(c:EngineProbeCve:EngineProbeRisk {probe_run: $run, probe_score: 9.8}), "
            "(c)-[:ENGINE_PROBE_AFFECTS {probe_since: 2026}]->(a), (c)-[:ENGINE_PROBE_AFFECTS]->(b)",
            parameters_={"run": run},
        )
        try:
            yield run
        finally:
            await writer.execute_query("MATCH (n) WHERE n.probe_run = $run DETACH DELETE n", parameters_={"run": run})
            await writer.execute_query("DROP INDEX engine_probe_repo_id IF EXISTS")


# --- The engine -----------------------------------------------------------------


async def test_the_server_is_the_configured_engine() -> None:
    await reporting_neo4j.check_engine_at_startup()
    info = await reporting_neo4j._get_async_neo4j_client().get_server_info()
    assert graph_engine.engine_of_agent(info.agent) is ENGINE


async def test_the_other_engine_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    other = GraphEngine.ARCADEDB if ENGINE is GraphEngine.NEO4J else GraphEngine.NEO4J
    monkeypatch.setattr(settings, "GRAPH_DB_ENGINE", other.value)
    with pytest.raises(graph_engine.GraphEngineMismatchError, match=f"GRAPH_DB_ENGINE={ENGINE.value}"):
        await reporting_neo4j.run_query("RETURN 1")
    result = await validate_query("RETURN 1")
    assert result.errors and f"GRAPH_DB_ENGINE={ENGINE.value}" in result.errors[0]


# --- Schema ---------------------------------------------------------------------


async def test_schema_lists_what_the_graph_holds(probe: str) -> None:
    schema = await reporting_neo4j.fetch_graph_schema()
    assert schema["engine"] == ENGINE.value
    assert {"EngineProbeRepo", "EngineProbeCve", "EngineProbeRisk"} <= set(schema["labels"])
    assert "ENGINE_PROBE_AFFECTS" in schema["relationship_types"]
    assert {"probe_name", "probe_score", "probe_since"} <= set(schema["property_keys"])
    assert any(index["name"] == "engine_probe_repo_id" for index in schema["indexes"])
    assert ("dialect" in schema) is (ENGINE is GraphEngine.ARCADEDB)


async def test_each_engines_property_type_procedure_answers(probe: str) -> None:
    procedure = {GraphEngine.NEO4J: "db.schema.nodeTypeProperties", GraphEngine.ARCADEDB: "meta.nodetypeproperties"}
    records = await reporting_neo4j.run_query(
        f"CALL {procedure[ENGINE]}() YIELD nodeLabels, propertyName "
        "WITH nodeLabels, propertyName WHERE 'EngineProbeCve' IN nodeLabels RETURN collect(propertyName) AS names"
    )
    assert "probe_score" in records[0]["names"]


# --- Results ----------------------------------------------------------------------


async def test_results_carry_string_element_ids_that_link_up(probe: str) -> None:
    records = await reporting_neo4j.run_query(
        "MATCH p = (c:EngineProbeCve {probe_run: $run})-[:ENGINE_PROBE_AFFECTS]->(:EngineProbeRepo) RETURN p",
        {"run": probe},
    )
    paths = [_serialize_neo4j_value(record["p"]) for record in records]
    assert len(paths) == 2
    node_ids = {node["id"] for path in paths for node in path["nodes"]}
    assert all(isinstance(node_id, str) for node_id in node_ids)
    assert len(node_ids) == 3
    rels = [rel for path in paths for rel in path["relationships"]]
    assert len({rel["id"] for rel in rels}) == 2
    assert all(rel["start_node_id"] in node_ids and rel["end_node_id"] in node_ids for rel in rels)

    found = await reporting_neo4j.run_query(
        "MATCH (n) WHERE elementId(n) = $id RETURN n.probe_run AS run", {"id": rels[0]["start_node_id"]}
    )
    assert [record["run"] for record in found] == [probe]


async def test_user_queries_cannot_write_even_past_validation(probe: str) -> None:
    """Refused on either dev server: by the read-only user on ArcadeDB, by the read access mode on Neo4j.

    The access mode is a routing hint no server has to honour; what a deployment relies on is the user.
    """
    with pytest.raises(neo4j.exceptions.Neo4jError) as refused:
        await reporting_neo4j.run_query("CREATE (:EngineProbeRepo {probe_run: $run, probe_id: 'w'})", {"run": probe})
    assert "AccessMode" in (refused.value.code or "") or "Forbidden" in (refused.value.code or "")
    async with _writer() as writer:
        records, _, _ = await writer.execute_query(
            "MATCH (n:EngineProbeRepo {probe_run: $run}) RETURN count(n) AS n", parameters_={"run": probe}
        )
    assert records[0]["n"] == 2


# --- Plans and warnings ---------------------------------------------------------


def _scans(plan: dict) -> list[str]:
    return [op.operator_type for op in graph_engine.plan_operators(plan, ENGINE) if op.is_unindexed_scan]


async def test_plans_read_the_same_on_either_engine(probe: str) -> None:
    seek = await validate_query("MATCH (r:EngineProbeRepo {probe_id: $id}) RETURN r", {"id": "a"})
    assert not seek.has_errors and _scans(seek.plan) == []

    label = await validate_query("MATCH (c:EngineProbeCve) RETURN c.probe_score")
    assert _scans(label.plan) == ["NodeByLabelScan"]

    every = await validate_query("MATCH (n) RETURN n LIMIT 1")
    assert _scans(every.plan) == ["AllNodesScan"]

    # The far end of a relationship is expanded to, not scanned for.
    expand = await validate_query(
        "MATCH (r:EngineProbeRepo {probe_id: $id})<-[:ENGINE_PROBE_AFFECTS]-(c) RETURN c", {"id": "a"}
    )
    assert "AllNodesScan" not in _scans(expand.plan)


async def test_a_cartesian_product_is_a_performance_warning(probe: str) -> None:
    result = await validate_query("MATCH (a:EngineProbeRepo), (c:EngineProbeCve) RETURN a.probe_id, c.probe_score")
    assert not result.has_errors
    assert any("cartesian product" in warning for warning in result.performance_warnings)


async def test_a_missing_parameter_is_a_warning(probe: str) -> None:
    result = await validate_query("MATCH (r:EngineProbeRepo) WHERE r.probe_id = $absent RETURN r")
    assert not result.has_errors
    assert any("absent" in warning for warning in result.warnings)


async def test_a_query_that_does_not_plan_gets_hints_from_the_servers_names(probe: str) -> None:
    reporting_neo4j.reset_graph_schema_cache()
    result = await validate_query(
        "MATCH (r:EngineProbeRepoo)<-[:ENGINE_PROBE_AFECTS]-(:EngineProbeCve) RETURN toLowerCase(r.probe_nme)"
    )
    assert result.has_errors
    assert result.warnings[0].startswith("No function `toLowerCase` on this database; did you mean")
    assert "No label `EngineProbeRepoo` in this graph; did you mean `EngineProbeRepo`?" in result.warnings
    assert (
        "No relationship type `ENGINE_PROBE_AFECTS` in this graph; did you mean `ENGINE_PROBE_AFFECTS`?"
        in result.warnings
    )
    # Property keys only from a schema something else has cached.
    assert not any("probe_nme" in warning for warning in result.warnings)
    await reporting_neo4j.fetch_graph_schema()
    result = await validate_query("MATCH (r:EngineProbeRepo) RETURN toLowerCase(r.probe_nme)")
    assert "No property `probe_nme` in this graph; did you mean `probe_name`?" in result.warnings


async def test_graph_explain_lists_operators_with_estimates(probe: str) -> None:
    result = await graph_tools._handle_explain({"query": "MATCH (c:EngineProbeCve) RETURN c"}, None)
    scans = [op for op in result["operators"] if op["operator_type"] == "NodeByLabelScan"]
    assert scans and scans[0]["estimated_rows"] is not None


# --- The graph__query guard ------------------------------------------------------


async def _guarded(query: str) -> dict:
    return await graph_tools._handle_query({"query": query}, None)


@pytest.fixture
def strict_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """A guard that refuses any scan of more than one node, so the probe graph is big enough to trip it."""
    monkeypatch.setattr(settings, "MCP_GRAPH_QUERY_REJECT_UNINDEXED", True)
    monkeypatch.setattr(settings, "MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS", 1)
    monkeypatch.setattr(settings, "MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS", settings.CartesianProductPolicy.SIZE)
    monkeypatch.setattr(settings, "MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS", True)
    monkeypatch.setattr(settings, "MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS", False)


@pytest.mark.parametrize(
    "query",
    [
        "UNWIND ['a', 'b'] AS k MATCH (r:EngineProbeRepo {probe_id: k, probe_run: '{run}'}) RETURN r.probe_name",
        "UNWIND ['a', 'b'] AS k MATCH (r:EngineProbeRepo) WHERE r.probe_id = k AND r.probe_run = '{run}' "
        "RETURN r.probe_name",
        "MATCH (r:EngineProbeRepo {probe_id: 'a', probe_run: '{run}'}) "
        "OPTIONAL MATCH (r)<-[:ENGINE_PROBE_AFFECTS]-(c) RETURN r.probe_name, c.probe_score",
        "MATCH p = (r:EngineProbeRepo {probe_id: 'a', probe_run: '{run}'})-[*1..2]-(m) RETURN length(p)",
        "MATCH (r:EngineProbeRepo) RETURN count(r)",
        "MATCH (a:EngineProbeRepo {probe_id: 'a', probe_run: '{run}'}), (b:EngineProbeRepo {probe_id: 'b', "
        "probe_run: '{run}'}) RETURN a.probe_name, b.probe_name",
    ],
)
async def test_the_guard_allows_index_lookups_and_counts(probe: str, strict_guard: None, query: str) -> None:
    result = await _guarded(query.replace("{run}", probe))
    assert "code" not in result, result
    assert result["results"]


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (r:EngineProbeRepo) WHERE r.probe_name = 'repo-a' RETURN r.probe_id",
        "MATCH (a:EngineProbeRepo), (c:EngineProbeCve) RETURN a.probe_id, c.probe_score",
    ],
)
async def test_the_guard_refuses_scans_it_sizes_past_the_limit(probe: str, strict_guard: None, query: str) -> None:
    result = await _guarded(query)
    assert result.get("code") == "query_plan_rejected", result


async def test_the_guard_can_refuse_every_cartesian_product(
    probe: str, strict_guard: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS", settings.CartesianProductPolicy.REJECT)
    result = await _guarded(
        f"MATCH (a:EngineProbeRepo {{probe_id: 'a', probe_run: '{probe}'}}), "
        f"(b:EngineProbeRepo {{probe_id: 'b', probe_run: '{probe}'}}) RETURN a.probe_name, b.probe_name"
    )
    assert result.get("code") == "query_plan_rejected", result
    assert result["cartesian_products"]


async def test_a_limit_bounds_a_scan(probe: str, strict_guard: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neo4j's estimate accounts for the LIMIT itself; on ArcadeDB, Seizu does."""
    monkeypatch.setattr(settings, "MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS", True)
    result = await _guarded("MATCH (r:EngineProbeRepo) RETURN r.probe_id LIMIT 1")
    assert "code" not in result, result
    assert len(result["results"]) == 1


@arcadedb_only
async def test_switched_off_a_limit_does_not_bound_an_arcadedb_scan(probe: str, strict_guard: None) -> None:
    result = await _guarded("MATCH (r:EngineProbeRepo) RETURN r.probe_id LIMIT 1")
    assert result.get("code") == "query_plan_rejected", result


@arcadedb_only
@pytest.mark.parametrize(
    "query",
    [
        # An indexed property compared with the node's own.
        "UNWIND ['a'] AS k MATCH (r:EngineProbeRepo) WHERE r.probe_id = r.probe_name RETURN r.probe_id",
        # With a value two evaluations can disagree on.
        "UNWIND ['a'] AS k MATCH (r:EngineProbeRepo) WHERE r.probe_id = toString(rand()) RETURN r.probe_id",
    ],
)
async def test_a_fallback_equality_arcadedb_cannot_look_up_is_a_scan(
    probe: str, strict_guard: None, query: str
) -> None:
    """ArcadeDB reads every node of the label for these.

    Neo4j plans them as index scans, which the guard does not size.
    """
    result = await _guarded(query)
    assert result.get("code") == "query_plan_rejected", result


@arcadedb_only
async def test_without_inference_a_fallback_lookup_is_a_scan(
    probe: str, strict_guard: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS", False)
    result = await _guarded(
        f"UNWIND ['a', 'b'] AS k MATCH (r:EngineProbeRepo {{probe_id: k, probe_run: '{probe}'}}) RETURN r.probe_name"
    )
    assert result.get("code") == "query_plan_rejected", result


# --- Graph sync -------------------------------------------------------------------


async def test_graph_sync_links_a_remediation_to_cartography_nodes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real statements, as graph sync's own identity, onto multi-label cartography nodes."""
    run = uuid.uuid4().hex
    monkeypatch.setattr(settings, "SEIZU_DEPLOYMENT_ID", f"engine-probe-{run}")
    url = f"https://github.com/engine-probe/{run}"
    async with _writer() as writer:
        await writer.execute_query(
            "CREATE (:CodeRepository:GitHubRepository {_ont_url: $url, probe_run: $run})"
            "<-[:AFFECTS]-(:CVE:Risk {_ont_cve_id: $cve, _module_name: 'cartography:github', probe_run: $run})",
            parameters_={"url": url, "cve": f"CVE-{run}", "run": run},
        )
        try:
            await graph.ensure_schema()
            await graph.upsert_instance()
            projection = NodeProjection(
                "SeizuRemediation",
                run,
                {
                    "remediation_id": run,
                    "repository_url": url,
                    "cve_ids": [f"CVE-{run}"],
                    "seizu_content_hash": "h",
                    "seizu_dataset": "remediations",
                },
            )
            await graph.upsert(projection)
            await graph.upsert(projection)  # replaces its edges
            records = await neo4j_client.run_read(
                "MATCH (m:SeizuRemediation {deployment_id: $deployment_id})-[e]->(x) RETURN type(e) AS t",
                {"deployment_id": settings.SEIZU_DEPLOYMENT_ID},
            )
            assert sorted(record["t"] for record in records) == ["SEIZU_ADDRESSES", "SEIZU_CHANGES"]
            await graph.delete("SeizuRemediation", run)
            await graph.delete_instance_if_empty()
        finally:
            await writer.execute_query("MATCH (n) WHERE n.probe_run = $run DETACH DELETE n", parameters_={"run": run})
            await writer.execute_query(
                "MATCH (n) WHERE n.deployment_id = $d DETACH DELETE n",
                parameters_={"d": settings.SEIZU_DEPLOYMENT_ID},
            )


async def test_graph_sync_links_a_plugins_record_to_every_image_of_its_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    """The statements generated for a workflow plugin's dataset, and the repairs of its links (WF-031).

    Named as the bundled Trivy plugin's, which the dev stack lets graph sync write.
    """

    async def read(keys: object) -> list[dict[str, str]]:
        return []

    dataset = GraphSyncDataset(
        name="image_scans",
        title="Scans",
        description="Scans.",
        label="SeizuTrivyImageScan",
        key="digest",
        properties=("digest",),
        synced=("Digest",),
        never_synced=(),
        read=read,
        links=(GraphSyncLink("SEIZU_SCANNED", "digest", "Image", "_ont_digest"),),
    )
    plugin = WorkflowPlugin("trivy", API_VERSION, workflows=[], graph_sync_datasets=[dataset])
    monkeypatch.setattr(plugin_loader, "workflow_plugins", lambda: (plugin,))
    run = uuid.uuid4().hex
    monkeypatch.setattr(settings, "SEIZU_DEPLOYMENT_ID", f"engine-probe-{run}")
    name = "trivy__image_scans"
    async with _writer() as writer:

        async def scanned() -> list[str]:
            result = await writer.execute_query(
                "MATCH (:SeizuTrivyImageScan {deployment_id: $d})-[:SEIZU_SCANNED]->(i) RETURN i.probe_name AS name",
                parameters_={"d": settings.SEIZU_DEPLOYMENT_ID},
            )
            return sorted(record["name"] for record in result.records)

        await writer.execute_query(
            "CREATE (:Image:EngineProbeImage {_ont_digest: $digest, probe_name: 'a', probe_run: $run}) "
            "CREATE (:Image:EngineProbeImage {_ont_digest: $digest, probe_name: 'b', probe_run: $run}) "
            "CREATE (:Image:EngineProbeImage {_ont_digest: 'other-' + $run, probe_name: 'c', probe_run: $run})",
            parameters_={"digest": run, "run": run},
        )
        try:
            await graph.ensure_schema()
            await graph.upsert_instance()
            projection = project_plugin_record(name, dataset, {"digest": run})
            await graph.upsert(projection)
            await graph.upsert(projection)  # replaces its edges
            assert await scanned() == ["a", "b"]
            assert await graph.list_synced("SeizuTrivyImageScan", name) == {run: projection.content_hash}
            assert await graph.repair_links(["SeizuTrivyImageScan"]) == 0

            await writer.execute_query(
                "MATCH (i:Image {probe_run: $run}) WHERE i.probe_name <> 'a' "
                "SET i._ont_digest = CASE i.probe_name WHEN 'b' THEN 'moved-' + $run ELSE $run END",
                parameters_={"run": run},
            )
            assert await graph.repair_links(["SeizuTrivyImageScan"]) == 2
            assert await scanned() == ["a", "c"]
            assert await graph.purge("SeizuTrivyImageScan", name) == 1
            await graph.delete_instance_if_empty()
        finally:
            await writer.execute_query("MATCH (n) WHERE n.probe_run = $run DETACH DELETE n", parameters_={"run": run})
            await writer.execute_query(
                "MATCH (n) WHERE n.deployment_id = $d DETACH DELETE n",
                parameters_={"d": settings.SEIZU_DEPLOYMENT_ID},
            )


async def test_graph_sync_follows_a_cve_shared_by_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    """Links reach a CVE through this repository's finding, and leave a finding that stops being one (WF-021)."""
    run = uuid.uuid4().hex
    monkeypatch.setattr(settings, "SEIZU_DEPLOYMENT_ID", f"engine-probe-{run}")
    url = f"https://github.com/engine-probe/{run}"
    async with _writer() as writer:

        async def addressed() -> list[str]:
            result = await writer.execute_query(
                "MATCH (:SeizuRemediation {deployment_id: $d})-[:SEIZU_ADDRESSES]->(c) RETURN c.probe_name AS name",
                parameters_={"d": settings.SEIZU_DEPLOYMENT_ID},
            )
            return sorted(record["name"] for record in result.records)

        await writer.execute_query(
            """
            CREATE (own:CodeRepository {_ont_url: $url, probe_run: $run})
            CREATE (other:CodeRepository {_ont_url: $url + '-other', probe_run: $run})
            CREATE (org:GitHubOrganization {probe_run: $run})
            CREATE (org)-[:OWNER]->(own) CREATE (org)-[:OWNER]->(other)
            CREATE (shared:CVE:EngineProbeCve {_ont_cve_id: $cve, probe_name: 'shared', probe_run: $run})
            CREATE (elsewhere:CVE:EngineProbeCve {_ont_cve_id: $cve, probe_name: 'elsewhere', probe_run: $run})
            CREATE (org)-[:RESOURCE]->(shared) CREATE (org)-[:RESOURCE]->(elsewhere)
            CREATE (a:Risk {probe_run: $run}) CREATE (a)-[:FOUND_IN]->(own) CREATE (a)-[:HAS_VULNERABILITY]->(shared)
            CREATE (b:Risk {probe_run: $run}) CREATE (b)-[:FOUND_IN]->(other) CREATE (b)-[:HAS_VULNERABILITY]->(shared)
            CREATE (c:Risk {probe_run: $run}) CREATE (c)-[:FOUND_IN]->(other)
            CREATE (c)-[:HAS_VULNERABILITY]->(elsewhere)
            CREATE (alert:Risk:CVE {_ont_cve_id: $cve, probe_name: 'alert', probe_run: $run})-[:FOUND_IN]->(own)
            """,
            parameters_={"url": url, "cve": f"CVE-{run}", "run": run},
        )
        try:
            await graph.ensure_schema()
            await graph.upsert_instance()
            await graph.upsert(
                NodeProjection(
                    "SeizuRemediation",
                    run,
                    {
                        "remediation_id": run,
                        "repository_url": url,
                        "cve_ids": [f"CVE-{run}"],
                        "seizu_content_hash": "h",
                        "seizu_dataset": "remediations",
                    },
                )
            )
            assert await addressed() == ["alert", "shared"]
            # As cartography 0.146.0 migrates an alert written by an earlier version.
            await writer.execute_query(
                "MATCH (n:CVE {probe_run: $run, probe_name: 'alert'}) REMOVE n:CVE, n._ont_cve_id",
                parameters_={"run": run},
            )
            await graph.repair_links(["SeizuRemediation"])
            assert await addressed() == ["shared"]
        finally:
            await writer.execute_query("MATCH (n) WHERE n.probe_run = $run DETACH DELETE n", parameters_={"run": run})
            await writer.execute_query(
                "MATCH (n) WHERE n.deployment_id = $d DETACH DELETE n",
                parameters_={"d": settings.SEIZU_DEPLOYMENT_ID},
            )


# --- ArcadeDB's lockdown ----------------------------------------------------------


@arcadedb_only
async def test_the_query_identity_cannot_write_in_any_session(probe: str) -> None:
    async with _driver(_auth("NEO4J_USER", "NEO4J_PASSWORD")) as reader:
        for cypher in (
            "CREATE (:EngineProbeRepo {probe_run: $run})",
            "MATCH (n:EngineProbeRepo {probe_run: $run}) SET n.pwned = true",
            "MATCH (n:EngineProbeCve {probe_run: $run}) DETACH DELETE n",
            "CREATE INDEX engine_probe_reader IF NOT EXISTS FOR (n:EngineProbeRepo) ON (n.pwned)",
            # A merge that matches nothing, so it must create.
            "CALL merge.node(['EngineProbeRepo'], {probe_run: $run, probe_id: 'merged'}) YIELD node RETURN node",
        ):
            with pytest.raises(neo4j.exceptions.Neo4jError):
                await reader.execute_query(cypher, parameters_={"run": probe})


@arcadedb_only
async def test_graph_sync_cannot_delete_cartography_records(probe: str) -> None:
    async with _driver(_auth("GRAPH_SYNC_NEO4J_USER", "GRAPH_SYNC_NEO4J_PASSWORD")) as graph_sync:
        for cypher in (
            "MATCH (n:EngineProbeCve {probe_run: $run}) DETACH DELETE n",
            "MATCH (:EngineProbeCve {probe_run: $run})-[e:ENGINE_PROBE_AFFECTS]->() DELETE e",
        ):
            with pytest.raises(neo4j.exceptions.Neo4jError):
                await graph_sync.execute_query(cypher, parameters_={"run": probe})


@arcadedb_only
async def test_no_service_identity_administers_users() -> None:
    for user_env, password_env in (
        ("NEO4J_USER", "NEO4J_PASSWORD"),
        ("GRAPH_SYNC_NEO4J_USER", "GRAPH_SYNC_NEO4J_PASSWORD"),
        ("CARTOGRAPHY_NEO4J_USER", "CARTOGRAPHY_NEO4J_PASSWORD"),
    ):
        async with _driver(_auth(user_env, password_env)) as identity:
            with pytest.raises(neo4j.exceptions.Neo4jError):
                await identity.execute_query("CREATE USER engine_probe SET PASSWORD 'engine-probe-password'")


@arcadedb_only
async def test_a_wrong_password_is_refused() -> None:
    async with _driver((settings.NEO4J_USER, "not-the-password")) as wrong:
        with pytest.raises(neo4j.exceptions.AuthError):
            await wrong.verify_connectivity()


@arcadedb_only
async def test_load_csv_reads_no_files_or_urls() -> None:
    async with _writer() as writer:
        for source in ("file:///etc/passwd", "http://169.254.169.254/latest/meta-data/"):
            with pytest.raises(neo4j.exceptions.Neo4jError):
                await writer.execute_query(f"LOAD CSV FROM '{source}' AS row RETURN row LIMIT 1")


@arcadedb_only
def test_the_http_server_is_not_reachable_from_other_containers() -> None:
    host = urlparse(settings.NEO4J_URI).hostname or "neo4j"
    with pytest.raises(OSError), socket.create_connection((host, 2480), timeout=3):
        pass
