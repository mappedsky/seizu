import logging
from dataclasses import replace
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


@pytest.mark.real_graph_engine_check
@pytest.mark.parametrize(
    "agent",
    ["Neo4j/5.26.0 compatible (ArcadeDB 26.11.1)", "Neo4j/5.26.0 compatible (ArcadeDB 25.12.9)"],
)
async def test_an_arcadedb_older_than_the_minimum_is_refused_every_time(mocker, agent):
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", "arcadedb")
    driver = _driver(agent)
    for _ in range(2):
        with pytest.raises(graph_engine.GraphEngineMismatchError, match="needs 26.12.1 or later"):
            await graph_engine.ensure_verified(driver, "bolt://a:7687")


@pytest.mark.real_graph_engine_check
@pytest.mark.parametrize(
    "agent", [ARCADEDB_AGENT, "Neo4j/5.26.0 compatible (ArcadeDB 26.12.2-SNAPSHOT)", "Neo4j/5.26.0 (ArcadeDB 27.1.1)"]
)
async def test_an_arcadedb_at_or_past_the_minimum_is_used(mocker, caplog, agent):
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", "arcadedb")
    await graph_engine.ensure_verified(_driver(agent), "bolt://a:7687")
    assert "cannot read the ArcadeDB version" not in caplog.text


@pytest.mark.real_graph_engine_check
async def test_an_arcadedb_without_a_readable_version_is_used_with_a_warning(mocker, caplog):
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", "arcadedb")
    await graph_engine.ensure_verified(_driver("Neo4j/5.26.0 compatible (ArcadeDB)"), "bolt://a:7687")
    assert "cannot read the ArcadeDB version" in caplog.text


def _syntax_error(message: str) -> neo4j.exceptions.Neo4jError:
    """An error as the driver builds it from a server's failure message."""
    return neo4j.exceptions.Neo4jError._hydrate_neo4j(code="Neo.ClientError.Statement.SyntaxError", message=message)


@pytest.mark.real_graph_engine_check
async def test_arcadedb_production_mode_is_logged(mocker, caplog):
    caplog.set_level(logging.INFO, logger=graph_engine.__name__)
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", "arcadedb")
    concealed = _syntax_error("The request failed. Check the server log for the details")
    await graph_engine.ensure_verified(_driver(ARCADEDB_AGENT, explain_error=concealed), "bolt://a:7687")
    assert "production server mode" in caplog.text


@pytest.mark.real_graph_engine_check
async def test_arcadedb_real_errors_are_not_logged(mocker, caplog):
    caplog.set_level(logging.INFO, logger=graph_engine.__name__)
    mocker.patch.object(settings, "GRAPH_DB_ENGINE", "arcadedb")
    real = _syntax_error("UnknownFunction: Unknown function 'seizu_engine_check'")
    await graph_engine.ensure_verified(_driver(ARCADEDB_AGENT, explain_error=real), "bolt://a:7687")
    assert "production server mode" not in caplog.text


def _error(code: str, message: str) -> neo4j.exceptions.Neo4jError:
    return neo4j.exceptions.Neo4jError._hydrate_neo4j(code=code, message=message)


CONCEALED = "The request failed. Check the server log for the details"


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("Neo.ClientError.Statement.SyntaxError", "not valid Cypher, or calls a function the database lacks"),
        ("Neo.ClientError.Procedure.ProcedureNotFound", "calls a procedure the database lacks"),
        ("Neo.ClientError.Statement.SemanticError", "uses a variable it never defines"),
        ("Neo.ClientError.Statement.ArithmeticError", "division by zero"),
        ("Neo.ClientError.Some.NewCode", "The database refused the query."),
    ],
)
def test_a_concealed_error_is_described_by_its_status_code(code, kind):
    error = _error(code, CONCEALED)
    assert graph_engine.is_concealed(error)
    message = graph_engine.error_message(error)
    assert kind in message
    assert "ArcadeDB in production mode" in message


def test_an_error_with_its_message_keeps_it():
    error = _error("Neo.ClientError.Statement.SyntaxError", "Unknown function 'nope'")
    assert not graph_engine.is_concealed(error)
    assert graph_engine.error_message(error) == "Unknown function 'nope'"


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
        PlanOperator("ProduceResults", "n", 10.0, depth=0),
        PlanOperator("NodeByLabelScan", "n:PX", 10.0, depth=1),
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
        PlanOperator("CartesianProduct", None, 2.0, depth=0),
        PlanOperator("NodeByLabelScan", "a:PX", 2.0, depth=1),
        PlanOperator("NodeByLabelScan", "b:PZ", 1.0, depth=1),
    ]


def test_arcadedb_fallback_all_nodes_scan_has_no_estimate():
    operators = graph_engine.plan_operators(_arcadedb_plan(TRADITIONAL_ALL_NODES), GraphEngine.ARCADEDB)
    assert operators[0] == PlanOperator("AllNodesScan", "n", None, fallback=True)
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


# A count ArcadeDB answers from its type statistics, printed above the plan it set aside.
COUNT_PUSH_DOWN = """Using Count Push-Down

Execution Plan:
+ COUNT CARTESIAN PRODUCT (2 disconnected parts)
  part 0:
    + TYPE COUNT OPTIMIZATION (Small)
  part 1:
    + TYPE COUNT OPTIMIZATION (Tag)

Using Cost-Based Query Optimizer (superseded by the count push-down above)

Physical Plan:
+ CartesianProduct [compact buffer] [cost=155.50, rows=101]
  + NodeByLabelScan(a:Small) [cost=101.00, rows=101]
  + NodeByLabelScan(b:Tag) [cost=1.00, rows=1]
"""

NESTED_CARTESIAN = """Physical Plan:
+ CartesianProduct [compact buffer] [cost=75052005.00, rows=150000000]
  + CartesianProduct [compact buffer] [cost=5500.00, rows=10000]
    + NodeByLabelScan(a:Small) [cost=100.00, rows=100]
    + NodeByLabelScan(b:Small) [filter: b.other = 1] [cost=100.00, rows=10]
  + NodeIndexSeek(c:Big) [index=big_key, key=1, filter: c.key = 1, cost=1505.00, rows=15000]
"""

TRADITIONAL_LOOKUPS = """Using Traditional Execution (Non-Optimized)

Execution Plan:
+ DUMMY ROW (for standalone expressions)
+ UNWIND [1,2] AS k
+ MATCH NODE (n:Big) [filter: n.key = k]
+ MATCH NODE (m:`My Label`)
+ PROJECT RETURN n.key
"""


def test_a_plan_arcadedb_set_aside_is_not_read():
    operators = graph_engine.plan_operators(_arcadedb_plan(COUNT_PUSH_DOWN), GraphEngine.ARCADEDB)
    assert [o.operator_type for o in operators] == [
        "COUNT CARTESIAN PRODUCT",
        "TYPE COUNT OPTIMIZATION",
        "TYPE COUNT OPTIMIZATION",
    ]
    assert graph_engine.plan_performance_warnings(operators, []) == []


def test_arcadedb_operators_carry_their_nesting_and_folded_filters():
    operators = graph_engine.plan_operators(_arcadedb_plan(NESTED_CARTESIAN), GraphEngine.ARCADEDB)
    assert [(o.operator_type, o.depth, o.filter) for o in operators] == [
        ("CartesianProduct", 0, None),
        ("CartesianProduct", 1, None),
        ("NodeByLabelScan", 2, None),
        ("NodeByLabelScan", 2, "b.other = 1"),
        ("NodeIndexSeek", 1, None),
    ]


def test_a_fallback_step_keeps_its_filter():
    operators = graph_engine.plan_operators(_arcadedb_plan(TRADITIONAL_LOOKUPS), GraphEngine.ARCADEDB)
    scans = [o for o in operators if o.is_unindexed_scan]
    assert [(o.details, o.filter, o.fallback) for o in scans] == [
        ("n:Big", "n.key = k", True),
        ("m:`My Label`", None, True),
    ]


@pytest.mark.parametrize("plan", [{}, {"args": {}}, {"args": {"string-representation": 3}}])
def test_an_arcadedb_plan_without_text_has_no_operators(plan):
    assert graph_engine.plan_operators(plan, GraphEngine.ARCADEDB) == []


# --- Index lookups ArcadeDB's fallback plans leave out --------------------------

SCHEMA_INDEXES = [
    {"name": "big_key", "type": "RANGE", "entity_type": "NODE", "labels_or_types": ["Big"], "properties": ["key"]},
    {"name": "big_name", "type": "FULLTEXT", "entity_type": "NODE", "labels_or_types": ["Big"], "properties": ["name"]},
    {"name": "pair", "type": "RANGE", "entity_type": "NODE", "labels_or_types": ["Pair"], "properties": ["a", "b"]},
    {"name": "mine", "type": "RANGE", "entity_type": "NODE", "labels_or_types": ["My Label"], "properties": ["id"]},
    {"name": "rel", "type": "RANGE", "entity_type": "RELATIONSHIP", "labels_or_types": ["REL"], "properties": ["k"]},
    {"name": "tokens", "type": "LOOKUP", "entity_type": "NODE", "labels_or_types": [], "properties": []},
]


def test_only_node_indexes_an_equality_match_uses_are_kept():
    assert graph_engine.equality_indexes(SCHEMA_INDEXES) == [
        graph_engine.NodeIndex("Big", frozenset({"key"})),
        graph_engine.NodeIndex("Pair", frozenset({"a", "b"})),
        graph_engine.NodeIndex("My Label", frozenset({"id"})),
    ]


def _inferred(query: str, step: str) -> str:
    text = f"Using Traditional Execution (Non-Optimized)\n\nExecution Plan:\n+ UNWIND [1] AS k\n+ {step}\n"
    operators = graph_engine.plan_operators(_arcadedb_plan(text), GraphEngine.ARCADEDB)
    inferred = graph_engine.infer_index_lookups(operators, query, graph_engine.equality_indexes(SCHEMA_INDEXES))
    return inferred[-1].operator_type


@pytest.mark.parametrize(
    ("query", "step", "operator_type"),
    [
        # The property map the plan leaves out.
        ("UNWIND [1] AS k MATCH (n:Big {key: k}) RETURN n", "MATCH NODE (n:Big)", "NodeIndexSeek"),
        ("UNWIND [1] AS k MATCH (n:`Big` {`key`: k}) RETURN n", "MATCH NODE (n:Big)", "NodeIndexSeek"),
        (
            "MATCH (m:`My Label` {id: $id}) OPTIONAL MATCH (m)--(x) RETURN x",
            "MATCH NODE (m:`My Label`)",
            "NodeIndexSeek",
        ),
        # An equality filter the plan does show.
        (
            "UNWIND [1] AS k MATCH (n:Big) WHERE n.key = k RETURN n",
            "MATCH NODE (n:Big) [filter: n.key = k]",
            "NodeIndexSeek",
        ),
        (
            "MATCH (n:Big) WHERE n.x > 1 AND n.key = 2",
            "MATCH NODE (n:Big) [filter: (n.x > 1 AND n.key = 2)]",
            "NodeIndexSeek",
        ),
        # Every property of a composite index, in the map or in the filter; ArcadeDB does not join the two.
        ("MATCH (p:Pair {a: 1, b: 2}) RETURN p", "MATCH NODE (p:Pair)", "NodeIndexSeek"),
        (
            "MATCH (p:Pair) WHERE p.a = 1 AND p.b = $b RETURN p",
            "MATCH NODE (p:Pair) [filter: (p.a = 1 AND p.b = $b)]",
            "NodeIndexSeek",
        ),
        ("MATCH (p:Pair {a: 1}) WHERE p.b = 2 RETURN p", "MATCH NODE (p:Pair) [filter: p.b = 2]", "NodeByLabelScan"),
        ("MATCH (p:Pair {a: 1}) RETURN p", "MATCH NODE (p:Pair)", "NodeByLabelScan"),
        # No equality index for the property, or none required of it.
        ("MATCH (n:Big {name: 'x'}) RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        ("MATCH (n:Big {other: 1}) RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        (
            "MATCH (n:Big) WHERE n.key = 1 OR n.x = 2",
            "MATCH NODE (n:Big) [filter: (n.key = 1 OR n.x = 2)]",
            "NodeByLabelScan",
        ),
        # A value known before the node is read: reversed, a parameter's function, an earlier variable.
        ("MATCH (n:Big) WHERE 2 = n.key", "MATCH NODE (n:Big) [filter: 2 = n.key]", "NodeIndexSeek"),
        (
            "MATCH (n:Big) WHERE n.key = toInteger($v)",
            "MATCH NODE (n:Big) [filter: n.key = toInteger($v)]",
            "NodeIndexSeek",
        ),
        ("MATCH (n:Big) WHERE n.key = s.ref", "MATCH NODE (n:Big) [filter: n.key = s.ref]", "NodeIndexSeek"),
        ("MATCH (n:Big) WHERE n.key = $n", "MATCH NODE (n:Big) [filter: n.key = $n]", "NodeIndexSeek"),
        ("MATCH (n:Big) WHERE n.key = 'n.x'", "MATCH NODE (n:Big) [filter: n.key = 'n.x']", "NodeIndexSeek"),
        # A value read from the candidate node itself: ArcadeDB scans to evaluate it.
        ("MATCH (n:Big) WHERE n.key = n.ref", "MATCH NODE (n:Big) [filter: n.key = n.ref]", "NodeByLabelScan"),
        (
            "MATCH (n:Big) WHERE n.key = n.other + 0",
            "MATCH NODE (n:Big) [filter: n.key = n.other + 0]",
            "NodeByLabelScan",
        ),
        ("MATCH (n:Big) WHERE n.ref = n.key", "MATCH NODE (n:Big) [filter: n.ref = n.key]", "NodeByLabelScan"),
        (
            "MATCH (n:Big) WHERE (n.key = n.ref AND n.x = 1)",
            "MATCH NODE (n:Big) [filter: (n.key = n.ref AND n.x = 1)]",
            "NodeByLabelScan",
        ),
        ("MATCH (n:Big {key: n.ref}) RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        ("MATCH (n:Big {key: coalesce(n.ref, 1)}) RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        ("MATCH (n:Big {x: 1, key: [1, 2][0]}) RETURN n", "MATCH NODE (n:Big)", "NodeIndexSeek"),
        # A map is looked up only when every value in it can be.
        ("MATCH (n:Big {key: 1, x: n.ref}) RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        # A value two evaluations can disagree on, a null, a pattern or a subquery: ArcadeDB scans.
        (
            "MATCH (n:Big) WHERE n.key = toInteger(rand() * 10)",
            "MATCH NODE (n:Big) [filter: n.key = toInteger(rand() * 10)]",
            "NodeByLabelScan",
        ),
        (
            "MATCH (n:Big) WHERE n.key = timestamp()",
            "MATCH NODE (n:Big) [filter: n.key = timestamp()]",
            "NodeByLabelScan",
        ),
        (
            "MATCH (n:Big) WHERE n.key = datetime.realtime()",
            "MATCH NODE (n:Big) [filter: n.key = datetime.realtime()]",
            "NodeByLabelScan",
        ),
        ("MATCH (n:Big) WHERE n.key = null", "MATCH NODE (n:Big) [filter: n.key = null]", "NodeByLabelScan"),
        (
            "MATCH (n:Big) WHERE n.key = COUNT { (s)-->() }",
            "MATCH NODE (n:Big) [filter: n.key = COUNT { (s)-->() }]",
            "NodeByLabelScan",
        ),
        (
            "MATCH (n:Big) WHERE n.key = size((s)--())",
            "MATCH NODE (n:Big) [filter: n.key = size((s)--())]",
            "NodeByLabelScan",
        ),
        ("MATCH (n:Big {key: randomUUID()}) RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        # Deterministic functions of a known value, as ArcadeDB counts them: looked up.
        (
            "MATCH (n:Big) WHERE (n.x > 1 AND n.key = toLower($v))",
            "MATCH NODE (n:Big) [filter: (n.x > 1 AND n.key = toLower($v))]",
            "NodeIndexSeek",
        ),
        ("MATCH (n:Big) WHERE n.key >= 1", "MATCH NODE (n:Big) [filter: n.key >= 1]", "NodeByLabelScan"),
        ("MATCH (n:Big) WHERE 1 <= n.key", "MATCH NODE (n:Big) [filter: 1 <= n.key]", "NodeByLabelScan"),
        ("MATCH (n:Big) WHERE n.key <> 1", "MATCH NODE (n:Big) [filter: n.key <> 1]", "NodeByLabelScan"),
        ("MATCH (n:Big) WHERE n.key =~ 'a'", "MATCH NODE (n:Big) [filter: n.key =~ 'a']", "NodeByLabelScan"),
        # The map belongs to another variable, another label, or a string.
        ("MATCH (x:Big {key: 1}), (n:Big) RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        ("MATCH (n:Other {key: 1}) RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        ("MATCH (n:Big) WHERE n.s = '(n:Big {key: 1})' RETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
        ("MATCH (n:Big) // (n:Big {key: 1})\nRETURN n", "MATCH NODE (n:Big)", "NodeByLabelScan"),
    ],
)
def test_a_fallback_label_scan_an_index_answers_is_read_as_a_lookup(query, step, operator_type):
    assert _inferred(query, step) == operator_type


def _union_of_fallback_scans(*steps: str) -> str:
    """A UNION plan whose branches each run one fallback step."""
    branches = "".join(
        f"  Branch {number}:\n  Execution Plan:\n  + {step}\n  + PROJECT RETURN n\n"
        for number, step in enumerate(steps, start=1)
    )
    return f"Using Per-Branch Planning (UNION)\n\nExecution Plan:\n+ UNION ({len(steps)} queries)\n{branches}"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        # A map in one branch says nothing of the same variable's scan in the other.
        (
            "MATCH (n:Big) RETURN n UNION MATCH (n:Big {key: 1}) RETURN n",
            ["NodeByLabelScan", "NodeByLabelScan"],
        ),
        (
            "MATCH (n:Big {key: 1}) RETURN n UNION MATCH (n) WHERE n:Big RETURN n",
            ["NodeByLabelScan", "NodeByLabelScan"],
        ),
        ("MATCH (n:Big {key: 1}) RETURN n UNION MATCH (n IS Big) RETURN n", ["NodeByLabelScan", "NodeByLabelScan"]),
        ("MATCH (n:Big {key: 1}) RETURN n UNION MATCH (n:(Big|X)) RETURN n", ["NodeByLabelScan", "NodeByLabelScan"]),
        # A binding the text cannot read leaves more steps than maps.
        ("MATCH (n:Big {key: 1}) RETURN n UNION MATCH (n:%) RETURN n", ["NodeByLabelScan", "NodeByLabelScan"]),
        # A quote in a comment does not hide what follows it.
        (
            "MATCH (n:Big {key: 1}) // don't\nRETURN n UNION MATCH (n:Big) RETURN n // it's",
            ["NodeByLabelScan", "NodeByLabelScan"],
        ),
        # Every binding is a lookup: so is every step.
        ("MATCH (n:Big {key: 1}) RETURN n UNION MATCH (n:Big {key: 2}) RETURN n", ["NodeIndexSeek", "NodeIndexSeek"]),
    ],
)
def test_a_map_is_not_read_into_a_step_it_cannot_be_tied_to(query, expected):
    operators = graph_engine.plan_operators(
        _arcadedb_plan(_union_of_fallback_scans("MATCH NODE (n:Big)", "MATCH NODE (n:Big)")), GraphEngine.ARCADEDB
    )
    inferred = graph_engine.infer_index_lookups(operators, query, graph_engine.equality_indexes(SCHEMA_INDEXES))
    assert [o.operator_type for o in inferred if o.operator_type in {"NodeByLabelScan", "NodeIndexSeek"}] == expected


def test_a_wide_union_of_one_binding_is_judged_once(monkeypatch):
    """Every branch binds the same variable and label: their maps are read once, not once per step."""
    branches = 2_000
    covered_calls = 0
    real_subset = frozenset.__le__

    class CountingIndexKeys(frozenset):
        def __le__(self, other):
            nonlocal covered_calls
            covered_calls += 1
            return real_subset(self, other)

    operators = graph_engine.plan_operators(
        _arcadedb_plan(_union_of_fallback_scans(*["MATCH NODE (n:Big)"] * branches)), GraphEngine.ARCADEDB
    )
    query = " UNION ".join(f"MATCH (n:Big {{key: {number}}}) RETURN n" for number in range(branches))
    indexes = [graph_engine.NodeIndex("Big", CountingIndexKeys({"key"}))]
    inferred = graph_engine.infer_index_lookups(operators, query, indexes)
    assert [o.operator_type for o in inferred if o.operator_type in {"NodeByLabelScan", "NodeIndexSeek"}] == [
        "NodeIndexSeek"
    ] * branches
    # Each map once, plus each step's own (empty) filter.
    assert covered_calls <= 2 * branches


def test_a_steps_own_filter_is_a_lookup_whatever_the_text_says():
    operators = graph_engine.plan_operators(
        _arcadedb_plan(_union_of_fallback_scans("MATCH NODE (n:Big)", "MATCH NODE (n:Big) [filter: n.key = 1]")),
        GraphEngine.ARCADEDB,
    )
    inferred = graph_engine.infer_index_lookups(
        operators,
        "MATCH (n:Big) RETURN n UNION MATCH (n:Big) WHERE n.key = 1 RETURN n",
        graph_engine.equality_indexes(SCHEMA_INDEXES),
    )
    assert [o.operator_type for o in inferred if o.operator_type in {"NodeByLabelScan", "NodeIndexSeek"}] == [
        "NodeByLabelScan",
        "NodeIndexSeek",
    ]


def test_an_optimized_scan_is_never_read_as_a_lookup():
    """The optimizer prints the index it uses; a scan it prints is a scan."""
    text = "Physical Plan:\n+ NodeByLabelScan(n:Big) [cost=150000.00, rows=150000]\n"
    operators = graph_engine.plan_operators(_arcadedb_plan(text), GraphEngine.ARCADEDB)
    inferred = graph_engine.infer_index_lookups(
        operators, "MATCH (n:Big {key: 1}) RETURN n", graph_engine.equality_indexes(SCHEMA_INDEXES)
    )
    assert inferred[0].operator_type == "NodeByLabelScan"


# --- The LIMIT ArcadeDB's estimates ignore ------------------------------------------

_BIG_SCAN = "Physical Plan:\n+ NodeByLabelScan(n:Big) [cost=150000.00, rows=150000]\n"
_FALLBACK = "Using Traditional Execution (Non-Optimized)\n\nExecution Plan:\n"


def _optimized(*steps: str) -> str:
    return (
        _BIG_SCAN
        + "Total Estimated Rows: 150000\n\nSteps After the Optimized Match:\n"
        + "".join(f"+ {step}\n" for step in steps)
    )


def _fallback(*steps: str) -> str:
    return _FALLBACK + "".join(f"+ {step}\n" for step in steps)


@pytest.mark.parametrize(
    ("query", "text", "rows"),
    [
        # Plain projections between the scan and a literal LIMIT: the LIMIT bounds what is read.
        ("MATCH (n:Big) RETURN n LIMIT 5", _optimized("PROJECT RETURN n", "LIMIT 5", "FINAL PROJECTION [n]"), 5.0),
        ("MATCH (n) RETURN n LIMIT 5", _fallback("MATCH NODE (n)", "PROJECT RETURN n", "LIMIT 5"), 5.0),
        (
            "MATCH (n:Big) RETURN n.key SKIP 10 LIMIT 5",
            _optimized("PROJECT RETURN n.key", "SKIP 10", "LIMIT 5", "FINAL PROJECTION [n.key]"),
            15.0,
        ),
        ("MATCH (n:Big) WITH n LIMIT 5 RETURN n.key", _optimized("WITH n LIMIT 5", "PROJECT RETURN n.key"), 5.0),
        (
            "MATCH (n:Big) WITH n.key AS k RETURN k LIMIT 5",
            _optimized("WITH n.key AS k", "PROJECT RETURN k", "LIMIT 5"),
            5.0,
        ),
        # `LIMIT 5 + 1` is printed evaluated.
        ("MATCH (n:Big) RETURN n LIMIT 5 + 1", _optimized("PROJECT RETURN n", "LIMIT 6"), 6.0),
        ("MATCH (n:Big) RETURN n.max LIMIT 5", _optimized("PROJECT RETURN n.max", "LIMIT 5"), 5.0),
        # A step that may read more rows than it passes on.
        (
            "MATCH (n:Big) RETURN DISTINCT n.other LIMIT 5",
            _optimized("PROJECT RETURN DISTINCT n.other", "LIMIT 5"),
            150000.0,
        ),
        (
            "MATCH (n:Big) RETURN n ORDER BY n.key LIMIT 5",
            _optimized("PROJECT RETURN n", "ORDER BY n.key ASC (top 5)", "LIMIT 5"),
            150000.0,
        ),
        (
            "MATCH (n:Big) RETURN n, count(*) LIMIT 5",
            _optimized("GROUP BY AGGREGATION [n] count(*)", "LIMIT 5"),
            150000.0,
        ),
        ("MATCH (n:Big) RETURN collect(n) LIMIT 5", _optimized("PROJECT RETURN collect(n)", "LIMIT 5"), 150000.0),
        (
            "MATCH (n:Big) WITH DISTINCT n.x AS x RETURN x LIMIT 5",
            _optimized("WITH DISTINCT n.x AS x", "LIMIT 5"),
            150000.0,
        ),
        (
            "MATCH (n:Big) WITH n WHERE n.x = 1 RETURN n LIMIT 5",
            _optimized("WITH n WHERE n.x = 1", "LIMIT 5"),
            150000.0,
        ),
        (
            "MATCH (n:Big) UNWIND [1, 2] AS x RETURN n, x LIMIT 5",
            _optimized("UNWIND [1,2] AS x", "PROJECT RETURN n, x", "LIMIT 5"),
            150000.0,
        ),
        (
            "MATCH (n:Big)-[:REL]->(s) RETURN s LIMIT 5",
            _fallback("MATCH NODE (n:Big)", "MATCH RELATIONSHIP (n)-[:REL]->(s)", "PROJECT RETURN s", "LIMIT 5"),
            None,
        ),
        (
            "MATCH (n:Big) OPTIONAL MATCH (n)-[:REL]->(s) RETURN n, s LIMIT 5",
            _fallback("MATCH NODE (n:Big)", "OPTIONAL MATCH (variables: s)", "PROJECT RETURN n, s", "LIMIT 5"),
            None,
        ),
        # A filter, a property map or another label: the scan may read everything to find five.
        (
            "MATCH (n:Big {other: 99}) RETURN n LIMIT 5",
            "Physical Plan:\n+ NodeByLabelScan(n:Big) [filter: n.other = 99] [cost=15000.00, rows=15000]\n"
            "\nSteps After the Optimized Match:\n+ PROJECT RETURN n\n+ LIMIT 5\n",
            15000.0,
        ),
        ("MATCH (n:Big {other: 99}) RETURN n LIMIT 5", _fallback("MATCH NODE (n:Big)", "LIMIT 5"), None),
        ("MATCH (n:Big WHERE n.x = 1) RETURN n LIMIT 5", _fallback("MATCH NODE (n:Big)", "LIMIT 5"), None),
        (
            "MATCH (n:Big:Tag) RETURN n LIMIT 5",
            _fallback("MATCH NODE (n:Big:Tag)", "PROJECT RETURN n", "LIMIT 5"),
            None,
        ),
        (
            "MATCH (n:Big) WHERE n.x = 1 RETURN n LIMIT 5",
            _fallback("MATCH NODE (n:Big) [filter: n.x = 1]", "LIMIT 5"),
            None,
        ),
        # A map in a string is not a map.
        ("MATCH (n:Big) RETURN n, '(n {a: 1})' LIMIT 5", _fallback("MATCH NODE (n:Big)", "LIMIT 5"), 5.0),
        # No LIMIT, or one the plan does not print as a number.
        ("MATCH (n:Big) RETURN n", _optimized("PROJECT RETURN n", "FINAL PROJECTION [n]"), 150000.0),
        ("MATCH (n:Big) RETURN n LIMIT $n", _optimized("PROJECT RETURN n", "LIMIT $n"), 150000.0),
        # A scan whose estimate is already below the LIMIT keeps it.
        ("MATCH (n:Big) RETURN n LIMIT 500000", _optimized("PROJECT RETURN n", "LIMIT 500000"), 150000.0),
    ],
)
def test_a_limit_bounds_a_scan_that_streams_into_it(query, text, rows):
    operators = graph_engine.plan_operators(_arcadedb_plan(text), GraphEngine.ARCADEDB)
    bounded = graph_engine.bound_scans_by_limit(operators, query)
    scans = [operator for operator in bounded if operator.is_unindexed_scan]
    assert scans[0].estimated_rows == rows
    # Only the scan's estimate changes.
    assert [replace(o, estimated_rows=None) for o in bounded] == [replace(o, estimated_rows=None) for o in operators]


def test_a_limit_bounds_only_its_own_union_branch():
    text = (
        "Using Per-Branch Planning (UNION)\n\nExecution Plan:\n+ UNION (2 queries)\n"
        "  Branch 1:\n  Execution Plan:\n  + MATCH NODE (n:Big)\n  + PROJECT RETURN n.key AS k\n  + LIMIT 5\n"
        "  Branch 2:\n  Execution Plan:\n  + MATCH NODE (m:Big)\n  + PROJECT RETURN m.key AS k\n"
    )
    operators = graph_engine.plan_operators(_arcadedb_plan(text), GraphEngine.ARCADEDB)
    bounded = graph_engine.bound_scans_by_limit(
        operators, "MATCH (n:Big) RETURN n.key AS k LIMIT 5 UNION MATCH (m:Big) RETURN m.key AS k"
    )
    assert [(o.details, o.estimated_rows) for o in bounded if o.is_unindexed_scan] == [("n:Big", 5.0), ("m:Big", None)]


def test_an_optimized_union_branch_is_not_bounded():
    """Each optimized branch opens with an `OPTIMIZED MATCH` step, which is not read as a scan."""
    text = (
        "Using Per-Branch Planning (UNION)\n\nExecution Plan:\n+ UNION (2 queries)\n"
        "  Branch 1:\n  Execution Plan:\n  + OPTIMIZED MATCH (physical operators)\n  Operator Tree:\n"
        "  + NodeByLabelScan(n:Big) [cost=150000.00, rows=150000]\n  + PROJECT RETURN k\n  + LIMIT 5\n"
    )
    operators = graph_engine.plan_operators(_arcadedb_plan(text), GraphEngine.ARCADEDB)
    bounded = graph_engine.bound_scans_by_limit(operators, "MATCH (n:Big) RETURN n.key AS k LIMIT 5 UNION ...")
    assert [o.estimated_rows for o in bounded if o.is_unindexed_scan] == [150000.0]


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
