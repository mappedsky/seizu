from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import neo4j
import pytest

from reporting import settings
from reporting.services import graph_engine
from reporting.services.graph_engine import GraphEngine, PlanOperator

ARCADEDB_AGENT = "Neo4j/5.26.0 compatible (ArcadeDB 26.12.1)"
NEO4J_AGENT = "Neo4j/2026.04.0"


def _arcadedb_plan(text: str) -> dict:
    return {"operatorType": "ArcadeDB.OpenCypher.Plan", "args": {"string-representation": text}, "children": []}


# Plan texts as ArcadeDB 26.12 returns them for the seed queries.
OPTIMIZED_INDEX_SEEK = """OpenCypher Native Execution Plan
=================================

Using Cost-Based Query Optimizer

Physical Plan:
+ NodeIndexSeek(n:GitHubRepository) [index=index_c7eb65, id=x, filter: n.id = x, cost=5.10, rows=1]

Total Estimated Cost: 5.10
Total Estimated Rows: 1

Steps After the Optimized Match:
+ PROJECT RETURN n
+ FINAL PROJECTION [n]
"""

OPTIMIZED_CARTESIAN = """Physical Plan:
+ CartesianProduct [compact buffer] [cost=7.00, rows=2]
  + NodeByLabelScan(a:PX) [cost=2.00, rows=2]
  + NodeByLabelScan(b:PZ) [cost=1.00, rows=1]
"""

TRADITIONAL_ALL_NODES = """Using Traditional Execution (Non-Optimized)

Execution Plan:
+ MATCH NODE (n)
+ PROJECT RETURN n
+ LIMIT 5
+ FINAL PROJECTION [n]
"""

TRADITIONAL_REBINDING = """Using Traditional Execution (Non-Optimized)

Execution Plan:
+ MATCH NODE (o:GitHubOrganization) [filter: ((o.id = 'https://github.com/' + $org OR o.username = $org))]
+ MATCH NODE (o)
+ MATCH RELATIONSHIP (o)-[:OWNER]->(r)
+ FILTER WHERE (coalesce(r.archived, false) = false)
+ OPTIONAL MATCH (variables: m) [matches reused per m, r]
    + MATCH NODE (r)
+ OPTIONAL MATCH (variables: d) [matches reused per d, m]
    + MATCH NODE (m)
+ GROUP BY AGGREGATION [r.fullname] count(DISTINCT m), count(DISTINCT d)
+ FINAL PROJECTION [repo, manifests, dependencies]
"""

UNION_BRANCHES = """Using Per-Branch Planning (UNION)

Execution Plan:
+ UNION (2 queries)
  Branch 1:
  Execution Plan:
  + MATCH NODE (n)
  + PROJECT RETURN n.id AS id
  Branch 2:
  Execution Plan:
  + MATCH NODE (n)
  + PROJECT RETURN n.id AS id
"""


# --- The setting and the server -------------------------------------------------


@pytest.mark.parametrize(("value", "engine"), [("neo4j", GraphEngine.NEO4J), (" ArcadeDB ", GraphEngine.ARCADEDB)])
def test_configured_engine(mocker, value, engine):
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", value)
    assert graph_engine.configured_engine() is engine


def test_an_unknown_engine_is_refused(mocker):
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", "memgraph")
    with pytest.raises(ValueError, match="neo4j, arcadedb"):
        graph_engine.configured_engine()


@pytest.mark.parametrize(
    ("agent", "engine"),
    [
        (ARCADEDB_AGENT, GraphEngine.ARCADEDB),
        (NEO4J_AGENT, GraphEngine.NEO4J),
        ("Neo4j/5.26.34", GraphEngine.NEO4J),
        ("Memgraph/2.0", None),
    ],
)
def test_engine_of_agent(agent, engine):
    assert graph_engine.engine_of_agent(agent) is engine


def _driver(agent: str, *, explain_error: Exception | None = None) -> MagicMock:
    driver = MagicMock()
    driver.get_server_info = AsyncMock(return_value=SimpleNamespace(agent=agent))
    driver.execute_query = AsyncMock(side_effect=explain_error)
    return driver


@pytest.mark.real_graph_engine_check
async def test_a_matching_server_is_checked_once_per_uri(mocker):
    driver = _driver(NEO4J_AGENT)
    await graph_engine.ensure_verified(driver, "bolt://a:7687")
    await graph_engine.ensure_verified(driver, "bolt://a:7687")
    assert driver.get_server_info.await_count == 1
    await graph_engine.ensure_verified(driver, "bolt://b:7687")
    assert driver.get_server_info.await_count == 2


@pytest.mark.real_graph_engine_check
async def test_a_server_of_the_other_engine_is_refused_every_time(mocker):
    driver = _driver(ARCADEDB_AGENT)
    for _ in range(2):
        with pytest.raises(graph_engine.GraphEngineMismatchError, match="set GRAPH_DB_ENGINE=arcadedb"):
            await graph_engine.ensure_verified(driver, "bolt://a:7687")


@pytest.mark.real_graph_engine_check
async def test_an_unknown_server_is_used_with_a_warning(caplog):
    driver = _driver("Memgraph/2.0")
    await graph_engine.ensure_verified(driver, "bolt://a:7687")
    assert "neither engine Seizu knows" in caplog.text


def _syntax_error(message: str) -> neo4j.exceptions.Neo4jError:
    """An error as the driver builds it from a server's failure message."""
    return neo4j.exceptions.Neo4jError._hydrate_neo4j(code="Neo.ClientError.Statement.SyntaxError", message=message)


@pytest.mark.real_graph_engine_check
async def test_arcadedb_production_mode_is_logged(mocker, caplog):
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", "arcadedb")
    concealed = _syntax_error("The request failed. Check the server log for the details")
    await graph_engine.ensure_verified(_driver(ARCADEDB_AGENT, explain_error=concealed), "bolt://a:7687")
    assert "production server mode" in caplog.text


@pytest.mark.real_graph_engine_check
async def test_arcadedb_real_errors_are_not_logged(mocker, caplog):
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", "arcadedb")
    real = _syntax_error("UnknownFunction: Unknown function 'seizu_engine_check'")
    await graph_engine.ensure_verified(_driver(ARCADEDB_AGENT, explain_error=real), "bolt://a:7687")
    assert "production server mode" not in caplog.text


@pytest.mark.real_graph_engine_check
async def test_startup_tolerates_an_unreachable_graph_but_not_a_mismatch(caplog):
    unreachable = MagicMock()
    unreachable.get_server_info = AsyncMock(side_effect=neo4j.exceptions.ServiceUnavailable("down"))
    await graph_engine.check_at_startup(unreachable, "bolt://a:7687")
    assert "checked on first use" in caplog.text
    with pytest.raises(graph_engine.GraphEngineMismatchError):
        await graph_engine.check_at_startup(_driver(ARCADEDB_AGENT), "bolt://a:7687")


# --- Plans --------------------------------------------------------------------------


def test_neo4j_plan_is_flattened_with_estimates():
    plan = {
        "operatorType": "ProduceResults@neo4j",
        "args": {"EstimatedRows": 10.0, "Details": "n"},
        "children": [{"operatorType": "NodeByLabelScan@neo4j", "args": {"EstimatedRows": 10.0, "Details": "n:PX"}}],
    }
    assert graph_engine.plan_operators(plan, GraphEngine.NEO4J) == [
        PlanOperator("ProduceResults", "n", 10.0),
        PlanOperator("NodeByLabelScan", "n:PX", 10.0),
    ]


def test_arcadedb_index_seek_is_not_a_scan():
    operators = graph_engine.plan_operators(_arcadedb_plan(OPTIMIZED_INDEX_SEEK), GraphEngine.ARCADEDB)
    assert [o.operator_type for o in operators] == ["NodeIndexSeek", "PROJECT RETURN", "FINAL PROJECTION"]
    assert operators[0].details == "n:GitHubRepository"
    assert operators[0].estimated_rows == 1.0
    assert not any(o.is_unindexed_scan for o in operators)


def test_arcadedb_optimized_operators_carry_their_estimates():
    operators = graph_engine.plan_operators(_arcadedb_plan(OPTIMIZED_CARTESIAN), GraphEngine.ARCADEDB)
    assert operators == [
        PlanOperator("CartesianProduct", None, 2.0),
        PlanOperator("NodeByLabelScan", "a:PX", 2.0),
        PlanOperator("NodeByLabelScan", "b:PZ", 1.0),
    ]


def test_arcadedb_fallback_all_nodes_scan_has_no_estimate():
    operators = graph_engine.plan_operators(_arcadedb_plan(TRADITIONAL_ALL_NODES), GraphEngine.ARCADEDB)
    assert operators[0] == PlanOperator("AllNodesScan", "n", None)
    assert operators[0].is_unindexed_scan


def test_arcadedb_rebinding_a_variable_is_not_a_scan():
    """`MATCH NODE (r)` after a step that bound `r` picks it up; it scans nothing."""
    operators = graph_engine.plan_operators(_arcadedb_plan(TRADITIONAL_REBINDING), GraphEngine.ARCADEDB)
    scans = [o for o in operators if o.is_unindexed_scan]
    assert [(o.operator_type, o.details) for o in scans] == [
        (
            "NodeByLabelScan",
            "o:GitHubOrganization",
        )
    ]
    assert [o.details for o in operators if o.operator_type == "Argument"] == ["o", "r", "m"]


def test_arcadedb_union_branches_do_not_share_variables():
    operators = graph_engine.plan_operators(_arcadedb_plan(UNION_BRANCHES), GraphEngine.ARCADEDB)
    assert [o.operator_type for o in operators if o.is_unindexed_scan] == ["AllNodesScan", "AllNodesScan"]


def test_a_string_literal_does_not_bind_a_variable():
    text = "+ MATCH NODE (a:X) [filter: a.name = 'n']\n+ MATCH NODE (n)\n"
    operators = graph_engine.plan_operators(_arcadedb_plan(text), GraphEngine.ARCADEDB)
    assert operators[1].operator_type == "AllNodesScan"


@pytest.mark.parametrize("plan", [{}, {"args": {}}, {"args": {"string-representation": 3}}])
def test_an_arcadedb_plan_without_text_has_no_operators(plan):
    assert graph_engine.plan_operators(plan, GraphEngine.ARCADEDB) == []


# --- Warnings ArcadeDB does not send ---------------------------------------------


def test_cartesian_product_warning_is_read_from_either_engines_plan():
    arcadedb = graph_engine.plan_operators(_arcadedb_plan(OPTIMIZED_CARTESIAN), GraphEngine.ARCADEDB)
    neo4j_plan = {"operatorType": "CartesianProduct@neo4j", "args": {}, "children": []}
    for operators in (arcadedb, graph_engine.plan_operators(neo4j_plan, GraphEngine.NEO4J)):
        assert graph_engine.plan_performance_warnings(operators, []) == [graph_engine.CARTESIAN_PRODUCT_WARNING]


def test_a_cartesian_product_the_server_reported_is_not_repeated():
    operators = graph_engine.plan_operators(_arcadedb_plan(OPTIMIZED_CARTESIAN), GraphEngine.ARCADEDB)
    sent = ["info: cartesian product. The disconnected pattern '(a), (b)' builds a cartesian product."]
    assert graph_engine.plan_performance_warnings(operators, sent) == []


def test_missing_parameters_are_named_for_arcadedb_only():
    query = "MATCH (n) WHERE n.a = $a AND n.b = $b AND n.c = '$notaparam' RETURN n"
    assert graph_engine.missing_parameter_warnings(query, {"a": 1}, GraphEngine.ARCADEDB) == [
        "The query uses parameter(s) $b, which were not provided; it cannot run without them."
    ]
    assert graph_engine.missing_parameter_warnings(query, {"a": 1, "b": 2}, GraphEngine.ARCADEDB) == []
    assert graph_engine.missing_parameter_warnings(query, None, GraphEngine.NEO4J) == []


# --- Procedures, schema, dialect ---------------------------------------------------


def test_each_engine_allows_its_own_property_type_procedures():
    neo4j_allowed = graph_engine.default_allowed_procedures(GraphEngine.NEO4J)
    arcadedb_allowed = graph_engine.default_allowed_procedures(GraphEngine.ARCADEDB)
    assert "db.schema.nodetypeproperties" in neo4j_allowed - arcadedb_allowed
    assert "meta.nodetypeproperties" in arcadedb_allowed - neo4j_allowed
    # Names, never namespaces: ArcadeDB's meta.* also holds procedures not vetted here.
    assert not any(name.endswith(".") for name in neo4j_allowed | arcadedb_allowed)


def test_property_key_queries_return_a_key_column():
    for engine in GraphEngine:
        assert all("AS key" in query for query in graph_engine.property_key_queries(engine))


def test_only_arcadedb_has_a_dialect_note():
    assert graph_engine.dialect_note(GraphEngine.NEO4J) == ""
    assert "meta.nodetypeproperties" in graph_engine.dialect_note(GraphEngine.ARCADEDB)
