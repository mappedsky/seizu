"""What Seizu does differently for each graph engine it speaks Bolt to.

``GRAPH_DB_ENGINE`` names the engine behind ``NEO4J_URI``: Neo4j, or ArcadeDB
through its Bolt plugin. Anything both engines answer the same way stays
engine-neutral where it is used; this module holds the rest (GE-001):

- identifying the server, and refusing one that is the other engine;
- the procedures user queries may call by default;
- the queries that list property keys;
- reading an ``EXPLAIN`` plan into operators and row estimates;
- the warnings read from a plan rather than sent by the server (GE-003);
- what a query writer needs to be told about the dialect.
"""

import logging
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import neo4j

from reporting import settings
from reporting.schema.mcp_config import cypher_parameter_names

logger = logging.getLogger(__name__)


class GraphEngine(StrEnum):
    NEO4J = "neo4j"
    ARCADEDB = "arcadedb"


class GraphEngineMismatchError(RuntimeError):
    """The server behind a graph URI identifies as a different engine than configured."""


def configured_engine() -> GraphEngine:
    """The engine ``GRAPH_DB_ENGINE`` names; raises ``ValueError`` for anything else."""
    value = settings.GRAPH_DB_ENGINE.strip().lower()
    try:
        return GraphEngine(value)
    except ValueError:
        choices = ", ".join(engine.value for engine in GraphEngine)
        raise ValueError(f"GRAPH_DB_ENGINE must be one of {choices}, not {settings.GRAPH_DB_ENGINE!r}") from None


def engine_of_agent(agent: str) -> GraphEngine | None:
    """The engine a Bolt server agent string names, or None when it names neither.

    ArcadeDB announces itself as ``Neo4j/5.26.0 compatible (ArcadeDB 26.12.1)``,
    so it is recognised before the ``Neo4j/`` prefix both share.
    """
    if "ArcadeDB" in agent:
        return GraphEngine.ARCADEDB
    if agent.startswith("Neo4j/"):
        return GraphEngine.NEO4J
    return None


# --- Identifying the server ---------------------------------------------------

#: URIs whose server has been checked against GRAPH_DB_ENGINE in this process.
_VERIFIED: set[str] = set()
#: ArcadeDB's reply to every failed query in its `production` server mode.
_CONCEALED_ERROR = "Check the server log for the details"


async def ensure_verified(driver: neo4j.AsyncDriver, uri: str) -> None:
    """Check once per URI that the server is the configured engine.

    Raises :class:`GraphEngineMismatchError` when it identifies as the other
    one, every time it is asked, so nothing is ever sent to a server Seizu would
    misread. A server naming neither engine is used with a warning. Connection
    errors propagate unchanged and leave the URI unverified, for the next call.
    """
    if uri in _VERIFIED:
        return
    expected = configured_engine()
    info = await driver.get_server_info()
    actual = engine_of_agent(info.agent)
    if actual is None:
        logger.warning(
            "graph engine: the server at %s identifies as %r, neither engine Seizu knows; treating it as %s",
            uri,
            info.agent,
            expected.value,
        )
    elif actual is not expected:
        raise GraphEngineMismatchError(
            f"GRAPH_DB_ENGINE is {expected.value!r}, but the server at {uri} identifies as {info.agent!r}: "
            f"set GRAPH_DB_ENGINE={actual.value}"
        )
    if expected is GraphEngine.ARCADEDB:
        await _warn_if_errors_concealed(driver, uri)
    _VERIFIED.add(uri)


async def _warn_if_errors_concealed(driver: neo4j.AsyncDriver, uri: str) -> None:
    """Log once when ArcadeDB replaces error messages with a generic one."""
    try:
        await driver.execute_query("EXPLAIN RETURN seizu_engine_check()")
    except neo4j.exceptions.Neo4jError as exc:
        if _CONCEALED_ERROR in (exc.message or ""):
            logger.warning(
                "graph engine: ArcadeDB at %s runs in production server mode, which sends every client the same "
                "generic error; query validation and repair will report that instead of the real problem. "
                "Run it in test or development mode to send the real message.",
                uri,
            )


def reset_verification() -> None:
    """Forget which servers were checked. For tests, and after GRAPH_DB_ENGINE changes."""
    _VERIFIED.clear()


async def check_at_startup(driver: neo4j.AsyncDriver, uri: str) -> None:
    """Fail startup on a wrong ``GRAPH_DB_ENGINE``; tolerate a graph that is not up yet.

    An unreachable server is checked again on first use instead.
    """
    try:
        await ensure_verified(driver, uri)
    except (neo4j.exceptions.ServiceUnavailable, neo4j.exceptions.SessionExpired, OSError):
        logger.warning("graph engine: %s is unreachable; its engine is checked on first use", uri)


# --- Procedures -----------------------------------------------------------------

# Read-only, side-effect-free procedures that do no network or filesystem I/O,
# by normalized (lowercase) name. The only procedures user queries may call
# unless QUERY_VALIDATOR_ALLOWED_PROCEDURES adds more.
_ALLOWED_PROCEDURES: dict[GraphEngine, frozenset[str]] = {
    GraphEngine.NEO4J: frozenset(
        {
            "db.labels",
            "db.relationshiptypes",
            "db.propertykeys",
            "db.schema.visualization",
            "db.schema.nodetypeproperties",
            "db.schema.reltypeproperties",
            "db.ping",
        }
    ),
    # ArcadeDB has no db.schema.*TypeProperties; meta.* are its counterparts,
    # with the same columns. Its other unprefixed procedures include writes
    # (merge.*, refactor.*), dynamic Cypher (do.when) and graph algorithms
    # (algo.*), so the list names procedures, never namespaces.
    GraphEngine.ARCADEDB: frozenset(
        {
            "db.labels",
            "db.relationshiptypes",
            "db.propertykeys",
            "db.schema.visualization",
            "db.ping",
            "meta.nodetypeproperties",
            "meta.reltypeproperties",
        }
    ),
}


def default_allowed_procedures(engine: GraphEngine) -> frozenset[str]:
    return _ALLOWED_PROCEDURES[engine]


# --- Schema introspection -----------------------------------------------------

# Each returns one `key` column. Neo4j's token list also keeps names no data
# uses any more; ArcadeDB's db.propertyKeys() lists only declared schema
# properties, which Cypher never declares, so its keys come from the data.
_PROPERTY_KEY_QUERIES: dict[GraphEngine, tuple[str, ...]] = {
    GraphEngine.NEO4J: ("CALL db.propertyKeys() YIELD propertyKey RETURN propertyKey AS key",),
    GraphEngine.ARCADEDB: (
        "CALL meta.nodetypeproperties() YIELD propertyName RETURN DISTINCT propertyName AS key",
        "CALL meta.reltypeproperties() YIELD propertyName RETURN DISTINCT propertyName AS key",
    ),
}


def property_key_queries(engine: GraphEngine) -> tuple[str, ...]:
    return _PROPERTY_KEY_QUERIES[engine]


# --- Plans ------------------------------------------------------------------------


@dataclass(frozen=True)
class PlanOperator:
    """One operator of an ``EXPLAIN`` plan, as either engine describes it.

    ``estimated_rows`` is None when the engine gave no estimate.
    """

    operator_type: str
    details: str | None
    estimated_rows: float | None

    @property
    def is_unindexed_scan(self) -> bool:
        """Enumerates nodes or relationships before filtering, rather than seeking an index."""
        return self.operator_type.endswith("Scan") and "Index" not in self.operator_type

    def as_dict(self) -> dict[str, Any]:
        return {"operator_type": self.operator_type, "details": self.details, "estimated_rows": self.estimated_rows}


def plan_operators(plan: dict[str, Any], engine: GraphEngine) -> list[PlanOperator]:
    """Every operator in a serialized plan, outermost first."""
    if engine is GraphEngine.ARCADEDB:
        args = plan.get("args") if isinstance(plan, dict) else None
        text = args.get("string-representation") if isinstance(args, dict) else None
        return _arcadedb_operators(text) if isinstance(text, str) else []
    return _neo4j_operators(plan)


def _neo4j_operators(plan: dict[str, Any]) -> list[PlanOperator]:
    found: list[PlanOperator] = []

    def visit(operator: Any) -> None:
        if not isinstance(operator, dict):
            return
        raw_args = operator.get("args")
        args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        details = args.get("Details")
        found.append(
            PlanOperator(
                operator_type=str(operator.get("operatorType") or "").split("@", 1)[0],
                details=str(details) if details is not None else None,
                estimated_rows=_as_rows(args.get("EstimatedRows")),
            )
        )
        for child in operator.get("children") or []:
            visit(child)

    visit(plan)
    return found


# One step of ArcadeDB's plan text, at any indentation: `+ NodeByLabelScan(n:X)
# [cost=2.00, rows=2]` from its optimizer, `+ MATCH NODE (n:X)` from the
# fallback executor, which gives no estimates.
_ARCADEDB_STEP = re.compile(r"^\s*\+\s+(?P<step>\S.*?)\s*$", re.MULTILINE)
_ARCADEDB_ROWS = re.compile(r"\brows=(?P<rows>\d+(?:\.\d+)?)")
_ARCADEDB_OPERATOR = re.compile(r"^(?P<name>[A-Z][a-z]\w*)(?:\((?P<details>[^)]*)\))?")
_ARCADEDB_MATCH_NODE = re.compile(r"^MATCH NODE \((?P<pattern>[^)]*)\)")
_ARCADEDB_KEYWORD_STEP = re.compile(r"^(?P<name>[A-Z][A-Z_]*(?: [A-Z][A-Z_]*)*)")


def _arcadedb_operators(text: str) -> list[PlanOperator]:
    # A UNION is planned branch by branch, and no branch sees another's variables.
    return [operator for branch in _ARCADEDB_BRANCH.split(text) for operator in _arcadedb_branch_operators(branch)]


_ARCADEDB_BRANCH = re.compile(r"^\s*Branch \d+:\s*$", re.MULTILINE)


def _arcadedb_branch_operators(text: str) -> list[PlanOperator]:
    found: list[PlanOperator] = []
    # Every identifier an earlier step names. The fallback executor writes
    # `MATCH NODE (r)` both to scan for a new `r` and to pick up an `r` an
    # earlier step bound (the far end of a relationship, an OPTIONAL MATCH's
    # variables); only the first kind is a scan.
    named: set[str] = set()
    for match in _ARCADEDB_STEP.finditer(text):
        step = match.group("step")
        rows_match = _ARCADEDB_ROWS.search(step)
        rows = float(rows_match.group("rows")) if rows_match else None
        if node := _ARCADEDB_MATCH_NODE.match(step):
            pattern = node.group("pattern")
            variable = _IDENTIFIER.match(pattern.strip())
            if ":" in pattern.split("{", 1)[0]:
                found.append(PlanOperator("NodeByLabelScan", pattern, rows))
            elif variable is None or variable.group(0) not in named:
                found.append(PlanOperator("AllNodesScan", pattern, rows))
            else:
                found.append(PlanOperator("Argument", pattern, rows))
        elif operator := _ARCADEDB_OPERATOR.match(step):
            found.append(PlanOperator(operator.group("name"), operator.group("details"), rows))
        elif keyword := _ARCADEDB_KEYWORD_STEP.match(step):
            found.append(PlanOperator(keyword.group("name"), step[keyword.end() :].strip() or None, rows))
        named.update(_IDENTIFIER.findall(_STRING_LITERAL.sub("", step)))
    return found


_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
_STRING_LITERAL = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")


def _as_rows(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


# --- Warnings ArcadeDB does not send ---------------------------------------------

#: Worded like Neo4j's own notification, so both engines read the same.
CARTESIAN_PRODUCT_WARNING = (
    "This query builds a cartesian product between disconnected patterns. If a part of the query contains "
    "multiple disconnected patterns, this builds a cartesian product between all those parts, which may "
    "produce a large amount of data and slow down query processing."
)


def plan_performance_warnings(operators: list[PlanOperator], server_warnings: list[str]) -> list[str]:
    """Performance warnings read from the plan, unless the server already sent its own.

    ArcadeDB sends none, and Neo4j sends its cartesian product warning at
    INFORMATION severity, below the WARNING floor the drivers are built with,
    so on either engine the plan is what reliably says so (GE-003).
    """
    if any("cartesian product" in warning.lower() for warning in server_warnings):
        return []
    if any(operator.operator_type == "CartesianProduct" for operator in operators):
        return [CARTESIAN_PRODUCT_WARNING]
    return []


def missing_parameter_warnings(query: str, params: dict[str, Any] | None, engine: GraphEngine) -> list[str]:
    """A warning naming the ``$parameters`` the query uses and the caller did not provide.

    Neo4j sends this with the plan itself; ArcadeDB plans the query without it.
    """
    if engine is GraphEngine.NEO4J:
        return []
    missing = sorted(cypher_parameter_names(query) - set(params or {}))
    if not missing:
        return []
    names = ", ".join(f"${name}" for name in missing)
    return [f"The query uses parameter(s) {names}, which were not provided; it cannot run without them."]


# --- The dialect -------------------------------------------------------------------

_DIALECT_NOTES: dict[GraphEngine, str] = {
    GraphEngine.NEO4J: "",
    GraphEngine.ARCADEDB: (
        "The graph database is ArcadeDB, which runs Neo4j-compatible Cypher. Where it differs: "
        "property names per label come from CALL meta.nodetypeproperties() (and meta.reltypeproperties() for "
        "relationships), with the columns of Neo4j's db.schema.nodeTypeProperties(), which does not exist here; "
        "db.schema.visualization() yields name, type and properties rather than nodes and relationships; "
        "elementId() values look like #12:0."
    ),
}


def dialect_note(engine: GraphEngine) -> str:
    """What a query writer must know about the engine's Cypher; empty for Neo4j."""
    return _DIALECT_NOTES[engine]
