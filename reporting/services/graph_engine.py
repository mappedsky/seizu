"""What Seizu does differently for each graph engine it speaks Bolt to.

``GRAPH_DB_ENGINE`` names the engine behind ``NEO4J_URI``: Neo4j, or ArcadeDB
through its Bolt plugin. Anything both engines answer the same way stays
engine-neutral where it is used; this module holds the rest (GE-001):

- identifying the server, and refusing one that is the other engine;
- the procedures user queries may call by default;
- the queries that list property keys;
- reading an ``EXPLAIN`` plan into operators and row estimates, and the
  index lookups ArcadeDB's fallback plans leave out, and the LIMIT its
  estimates ignore;
- the warnings read from a plan rather than sent by the server (GE-003);
- what a failure was when ArcadeDB withholds its message (GE-007);
- what a query writer needs to be told about the dialect.
"""

import logging
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

import neo4j

from reporting import settings
from reporting.schema.mcp_config import cypher_parameter_names, masked_cypher

logger = logging.getLogger(__name__)


class GraphEngine(StrEnum):
    NEO4J = "neo4j"
    ARCADEDB = "arcadedb"


class GraphEngineMismatchError(RuntimeError):
    """The server behind a graph URI identifies as a different engine than configured, or one too old."""


#: The oldest ArcadeDB Seizu runs on: the first whose Bolt server enforces the
#: client's transaction timeout and reads a session's access mode.
MIN_ARCADEDB_VERSION = (26, 12, 1)
_ARCADEDB_VERSION = re.compile(r"ArcadeDB (?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)")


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
    """Check once per URI, for the life of the process, that the server is the configured engine.

    Raises :class:`GraphEngineMismatchError` when it identifies as the other
    one, or as an ArcadeDB older than :data:`MIN_ARCADEDB_VERSION`, every time
    it is asked, so nothing is ever sent to a server Seizu would misread. A
    server swapped behind a URI that already passed is not checked again. A
    server naming neither engine is used with a warning. Connection errors
    propagate unchanged and leave the URI unverified, for the next call.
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
    if actual is GraphEngine.ARCADEDB:
        _check_arcadedb_version(info.agent, uri)
    if expected is GraphEngine.ARCADEDB:
        await _note_if_errors_concealed(driver, uri)
    _VERIFIED.add(uri)


def _check_arcadedb_version(agent: str, uri: str) -> None:
    """Refuse an ArcadeDB older than :data:`MIN_ARCADEDB_VERSION`; warn when its version cannot be read."""
    match = _ARCADEDB_VERSION.search(agent)
    minimum = ".".join(str(part) for part in MIN_ARCADEDB_VERSION)
    if match is None:
        logger.warning(
            "graph engine: cannot read the ArcadeDB version from %r at %s; Seizu needs %s or later", agent, uri, minimum
        )
        return
    version = (int(match["major"]), int(match["minor"]), int(match["patch"]))
    if version < MIN_ARCADEDB_VERSION:
        raise GraphEngineMismatchError(
            f"The server at {uri} runs ArcadeDB {match['major']}.{match['minor']}.{match['patch']}, "
            f"and Seizu needs {minimum} or later"
        )


async def _note_if_errors_concealed(driver: neo4j.AsyncDriver, uri: str) -> None:
    """Log once when ArcadeDB withholds the reason a query failed (GE-007)."""
    try:
        await driver.execute_query("EXPLAIN RETURN seizu_engine_check()")
    except neo4j.exceptions.Neo4jError as exc:
        if is_concealed(exc):
            logger.info(
                "graph engine: ArcadeDB at %s runs in production server mode, which does not say why a query "
                "failed; Seizu reports the kind of error and what it can tell from the query instead.",
                uri,
            )


# --- Errors -----------------------------------------------------------------------

# What a failure was, by the status code ArcadeDB still sends when production
# mode withholds the message.
_CONCEALED_ERROR_KINDS: dict[str, str] = {
    "Neo.ClientError.Statement.SyntaxError": "The query is not valid Cypher, or calls a function the database lacks.",
    "Neo.ClientError.Statement.SemanticError": (
        "The query is not valid: for example, it uses a variable it never defines."
    ),
    "Neo.ClientError.Procedure.ProcedureNotFound": "The query calls a procedure the database lacks.",
    "Neo.ClientError.Procedure.ProcedureCallFailed": "A procedure the query calls failed.",
    "Neo.ClientError.Statement.ArgumentError": "A function or procedure was given an argument it does not accept.",
    "Neo.ClientError.Statement.TypeError": "The query used a value of the wrong type.",
    "Neo.ClientError.Statement.ArithmeticError": "The query failed on arithmetic, such as a division by zero.",
    "Neo.ClientError.Statement.ParameterMissing": "The query uses a parameter that was not given.",
    "Neo.ClientError.Statement.EntityNotFound": "The query refers to a node or relationship that no longer exists.",
    "Neo.ClientError.Statement.ExternalResourceFailed": "The query could not read an external resource.",
    "Neo.ClientError.Transaction.TransactionTimedOutClientConfiguration": "The query ran out of time.",
    "Neo.ClientError.Transaction.Terminated": "The query was stopped before it finished.",
    "Neo.ClientError.Security.Forbidden": "The database user Seizu queries as may not do what the query asks.",
}
_CONCEALED_ERROR_SUFFIX = "The database is ArcadeDB in production mode, which does not say more."


def is_concealed(exc: neo4j.exceptions.Neo4jError) -> bool:
    """Whether ArcadeDB's production mode replaced the error's message with its generic one."""
    return _CONCEALED_ERROR in (exc.message or "")


def error_message(exc: neo4j.exceptions.Neo4jError) -> str:
    """The error's message, or, where it was withheld, the kind of error its status code names."""
    message = exc.message or str(exc)
    if not is_concealed(exc):
        return message
    kind = _CONCEALED_ERROR_KINDS.get(exc.code or "", "The database refused the query.")
    return f"{kind} {_CONCEALED_ERROR_SUFFIX}"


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

    ``estimated_rows`` is None when the engine gave no estimate. ``depth`` is
    the operator's nesting in the plan tree, which is listed outermost first, so
    an operator's inputs are the deeper ones that follow it.
    """

    operator_type: str
    details: str | None
    estimated_rows: float | None
    depth: int = 0
    #: A filter the engine folded into this operator, whose ``estimated_rows``
    #: then counts the rows the filter keeps rather than the rows read.
    filter: str | None = None
    #: Written by ArcadeDB's fallback executor, whose steps omit the property
    #: map a pattern matches on.
    fallback: bool = False
    #: Which UNION branch of an ArcadeDB plan the operator belongs to; 0 otherwise.
    branch: int = 0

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

    def visit(operator: Any, depth: int) -> None:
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
                depth=depth,
            )
        )
        for child in operator.get("children") or []:
            visit(child, depth + 1)

    visit(plan, 0)
    return found


# One step of ArcadeDB's plan text, at any indentation (two spaces a level):
# `+ NodeByLabelScan(n:X) [cost=2.00, rows=2]` from its optimizer,
# `+ MATCH NODE (n:X)` from the fallback executor, which gives no estimates.
_ARCADEDB_STEP = re.compile(r"^(?P<indent>[ \t]*)\+[ \t]+(?P<step>\S.*?)[ \t]*$", re.MULTILINE)
_ARCADEDB_ROWS = re.compile(r"\brows=(?P<rows>\d+(?:\.\d+)?)")
_ARCADEDB_OPERATOR = re.compile(r"^(?P<name>[A-Z][a-z]\w*)(?:\((?P<details>[^)]*)\))?")
_ARCADEDB_MATCH_NODE = re.compile(r"^MATCH NODE \((?P<pattern>[^)]*)\)")
_ARCADEDB_KEYWORD_STEP = re.compile(r"^(?P<name>[A-Z][A-Z_]*(?: [A-Z][A-Z_]*)*)")
# Printed before a plan ArcadeDB set aside for another (a count it answers from
# its type statistics): what follows does not run.
_ARCADEDB_SUPERSEDED = re.compile(r"^.*\(superseded by\b.*$", re.MULTILINE)
_ARCADEDB_FILTER = "[filter: "


def _arcadedb_operators(text: str) -> list[PlanOperator]:
    # A UNION is planned branch by branch, and no branch sees another's variables.
    return [
        replace(operator, branch=number) if number else operator
        for number, branch in enumerate(_ARCADEDB_BRANCH.split(text))
        for operator in _arcadedb_branch_operators(_arcadedb_executed(branch))
    ]


_ARCADEDB_BRANCH = re.compile(r"^\s*Branch \d+:\s*$", re.MULTILINE)


def _arcadedb_executed(text: str) -> str:
    """The part of a plan's text that runs, without a plan it printed as superseded."""
    superseded = _ARCADEDB_SUPERSEDED.search(text)
    return text[: superseded.start()] if superseded else text


def _arcadedb_filter(step: str) -> str | None:
    """A filter folded into a step: `[filter: n.x = 1] [cost=…]`, or `[filter: n.x = k]` at its end."""
    start = step.find(_ARCADEDB_FILTER)
    if start < 0:
        return None
    body = step[start + len(_ARCADEDB_FILTER) :]
    cost = body.find("] [cost=")
    end = cost if cost >= 0 else body.rfind("]")
    return (body[:end] if end >= 0 else body).strip() or None


def _arcadedb_branch_operators(text: str) -> list[PlanOperator]:
    found: list[PlanOperator] = []
    # Every identifier an earlier step names. The fallback executor writes
    # `MATCH NODE (r)` both to scan for a new `r` and to pick up an `r` an
    # earlier step bound (the far end of a relationship, an OPTIONAL MATCH's
    # variables); only the first kind is a scan.
    named: set[str] = set()
    for match in _ARCADEDB_STEP.finditer(text):
        step = match.group("step")
        depth = len(match.group("indent").expandtabs(2)) // 2
        rows_match = _ARCADEDB_ROWS.search(step)
        rows = float(rows_match.group("rows")) if rows_match else None
        if node := _ARCADEDB_MATCH_NODE.match(step):
            pattern = node.group("pattern")
            variable = _IDENTIFIER.match(pattern.strip())
            if ":" in pattern.split("{", 1)[0]:
                operator_type = "NodeByLabelScan"
            elif variable is None or variable.group(0) not in named:
                operator_type = "AllNodesScan"
            else:
                operator_type = "Argument"
            found.append(PlanOperator(operator_type, pattern, rows, depth, _arcadedb_filter(step), fallback=True))
        elif operator := _ARCADEDB_OPERATOR.match(step):
            name = operator.group("name")
            folded = _arcadedb_filter(step) if name.endswith("Scan") else None
            found.append(PlanOperator(name, operator.group("details"), rows, depth, folded))
        elif keyword := _ARCADEDB_KEYWORD_STEP.match(step):
            found.append(PlanOperator(keyword.group("name"), step[keyword.end() :].strip() or None, rows, depth))
        named.update(_IDENTIFIER.findall(_STRING_LITERAL.sub("", step)))
    return found


_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
_STRING_LITERAL = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")


# --- Index lookups ArcadeDB's fallback plans leave out -------------------------


@dataclass(frozen=True)
class NodeIndex:
    """An index an equality match on a node's properties can be answered from."""

    label: str
    properties: frozenset[str]


# Index types no `=` match is answered from.
_NOT_FOR_EQUALITY = ("FULLTEXT", "FULL_TEXT", "VECTOR", "LOOKUP", "POINT")


def equality_indexes(indexes: list[dict[str, Any]]) -> list[NodeIndex]:
    """The node indexes in a schema's ``indexes`` list that an equality match can use."""
    found: list[NodeIndex] = []
    for index in indexes:
        kind = str(index.get("type") or "").upper()
        labels = index.get("labels_or_types") or []
        properties = index.get("properties") or []
        if str(index.get("entity_type") or "NODE").upper() != "NODE" or not properties or len(labels) != 1:
            continue
        if any(marker in kind for marker in _NOT_FOR_EQUALITY):
            continue
        found.append(NodeIndex(str(labels[0]), frozenset(str(name) for name in properties)))
    return found


_NAME = r"(?:[A-Za-z_]\w*|`(?:[^`]|``)+`)"
# A variable and the label expression after it, as a node pattern `(n:A:B {…})`,
# `(n IS A)` or `(n:(A|B))` gives it, or a label test such as `WHERE n:A`, with
# the property map when a node pattern has one.
_LABELLED = re.compile(
    rf"(?P<open>\(\s*)?(?<![\w`$.])(?P<variable>{_NAME})"
    rf"(?:\s*:|\s+(?i:IS)\s+)(?P<labels>\s*[!(]*\s*{_NAME}(?:\s*\)*\s*[:&|]\s*[!(]*\s*{_NAME})*)"
    rf"\s*\)*\s*(?:\{{(?P<map>[^{{}}]*)\}})?"
)
_LABEL_NAME = re.compile(rf":\s*(?P<name>{_NAME})")
_MAP_ENTRY = re.compile(rf"^\s*(?P<key>{_NAME})\s*:(?P<value>.*)$", re.DOTALL)
_AND = re.compile(r"\s+AND\s+", re.IGNORECASE)
_OR_XOR_NOT = re.compile(r"\b(?:OR|XOR|NOT)\b", re.IGNORECASE)


def _unquote(name: str) -> str:
    return name[1:-1].replace("``", "`") if name.startswith("`") else name


def _pattern_labels(text: str) -> set[str]:
    return {_unquote(match.group("name")) for match in _LABEL_NAME.finditer(text)}


@dataclass(frozen=True)
class _LabelledVariable:
    """One place the query gives a variable labels: what it names, and the keys of its property map."""

    labels: frozenset[str]
    keys: frozenset[str]


def _top_level_entries(text: str) -> list[str]:
    """``text`` split at the commas outside brackets; string literals must already be masked."""
    entries: list[str] = []
    depth = 0
    start = 0
    for position, character in enumerate(text):
        if character in "([{":
            depth += 1
        elif character in ")]}":
            depth -= 1
        elif character == "," and depth == 0:
            entries.append(text[start:position])
            start = position + 1
    entries.append(text[start:])
    return entries


def _names_variable(variable: str, expression: str) -> bool:
    """Whether ``expression`` reads ``variable`` (not a parameter or property of that name)."""
    name = re.escape(variable)
    return re.search(rf"(?<![\w`$.]){name}(?![\w`])|`{name}`", expression) is not None


# Functions ArcadeDB does not take a lookup value from: those whose answer can
# change between two calls, and aggregations.
_UNSTABLE_FUNCTION = re.compile(
    r"\b(?:rand|randomUUID|timestamp|\w+\.(?:realtime|statement|transaction)"
    r"|count|collect|sum|avg|min|max|stDev|stDevP|percentileCont|percentileDisc)\s*\(",
    re.IGNORECASE,
)
# A pattern, a subquery or a map: read from the graph, or not a value a lookup takes.
_NOT_A_KEY = re.compile(r"[{}]|--|->|<-|-\s*\[|\]\s*-")


def _balanced(value: str) -> str:
    """``value`` without the unmatched parentheses splitting a conjunction at ``AND`` left at its ends."""
    value = value.strip()
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1].rstrip()
    while value.startswith("(") and value.count("(") > value.count(")"):
        value = value[1:].lstrip()
    return value


def _seekable(variable: str, value: str) -> bool:
    """Whether ArcadeDB's fallback executor can look ``value`` up before reading ``variable``'s node.

    It needs a value that does not read the node, that two evaluations give
    alike (no ``rand()``, clock, aggregation, pattern or subquery) and that is
    not null; anything else, or anything this cannot tell, it scans for.
    Strings must already be masked.
    """
    value = _balanced(value)
    return (
        bool(value)
        and value.upper() != "NULL"
        and not _names_variable(variable, value)
        and _UNSTABLE_FUNCTION.search(value) is None
        and _NOT_A_KEY.search(value) is None
    )


def _lookup_keys(variable: str, mapped: str) -> frozenset[str]:
    """The keys of a property map ArcadeDB can look up: none unless every value in it can be."""
    keys: set[str] = set()
    for entry in _top_level_entries(mapped):
        match = _MAP_ENTRY.match(entry)
        if match is None or not _seekable(variable, match.group("value")):
            return frozenset()
        keys.add(_unquote(match.group("key")))
    return frozenset(keys)


def _labelled_variables(query: str) -> dict[str, list[_LabelledVariable]]:
    """Per variable, every place the query gives it labels; only a node pattern's map yields keys."""
    found: dict[str, list[_LabelledVariable]] = {}
    for match in _LABELLED.finditer(masked_cypher(query)):
        variable = _unquote(match.group("variable"))
        labels = frozenset(_unquote(name) for name in re.findall(_NAME, match.group("labels")))
        mapped = match.group("open") is not None and match.group("map") is not None
        keys = _lookup_keys(variable, match.group("map")) if mapped else frozenset()
        found.setdefault(variable, []).append(_LabelledVariable(labels, keys))
    return found


def _equality_filter_properties(variable: str, condition: str | None) -> set[str]:
    """The properties of ``variable`` a filter, when it is only a conjunction, requires to equal a value
    ArcadeDB can look up before reading the node (see ``_seekable``).
    """
    if not condition:
        return set()
    condition = _STRING_LITERAL.sub("''", condition)
    if _OR_XOR_NOT.search(condition):
        return set()
    name = re.escape(variable)
    prop = rf"\(*\s*{name}\s*\.\s*(?P<key>{_NAME})\s*\)*"
    forward = re.compile(rf"^{prop}=(?![=~])(?P<value>.*)$")
    reverse = re.compile(rf"^(?P<value>[^=]*?)(?<![<>!=])=\s*{prop}$")
    names: set[str] = set()
    for conjunct in _AND.split(condition):
        match = forward.match(conjunct.strip()) or reverse.match(conjunct.strip())
        if match and _seekable(variable, match.group("value")):
            names.add(_unquote(match.group("key")))
    return names


def _scanned_variable(operator: PlanOperator) -> tuple[str, set[str]] | None:
    """The variable and labels a fallback label scan reads, or None for any other step."""
    if not (operator.fallback and operator.operator_type == "NodeByLabelScan" and operator.details):
        return None
    pattern = operator.details.split("{", 1)[0].strip()
    variable_match = re.match(_NAME, pattern)
    labels = _pattern_labels(pattern)
    if not variable_match or not labels:
        return None
    return _unquote(variable_match.group(0)), labels


def infer_index_lookups(operators: list[PlanOperator], query: str, indexes: list[NodeIndex]) -> list[PlanOperator]:
    """Read the label scans of ArcadeDB's fallback plan that an index answers as index lookups.

    The fallback executor answers `(n:Label {key: …})`, and `n.key = …` in a
    filter, from an index on `Label(key)` when it can look the value up before
    reading the node, but prints both as `MATCH NODE (n:Label)`, without the
    map. It does not join the two into one key. A step is read as a lookup when
    its own filter requires every property of one of the label's equality
    indexes to equal such a value, or the map the query's text ties it to does.

    The plan does not say which pattern a step came from, and a variable can be
    bound afresh in another UNION branch, a subquery or after a ``WITH``. So the
    text ties a step to maps only when every place the query gives that
    variable that label is a node pattern whose map covers an index, and there
    are at least as many of them as such steps; anything else stays a scan.
    String literals and comments are masked before the text is read.
    """
    by_label: dict[str, list[frozenset[str]]] = {}
    for index in indexes:
        by_label.setdefault(index.label, []).append(index.properties)

    def covered(label: str, keys: Iterable[str]) -> bool:
        required = set(keys)
        return any(properties <= required for properties in by_label.get(label, []))

    scanned = [_scanned_variable(operator) for operator in operators]
    steps_of: Counter[tuple[str, str]] = Counter(
        (scan[0], label) for scan in scanned if scan is not None for label in scan[1]
    )
    labelled: dict[str, list[_LabelledVariable]] | None = None
    # Whether the text's maps tie every step of a variable and label to an
    # index: the same for each such step, so decided once per pair.
    maps_cover: dict[tuple[str, str], bool] = {}

    def tied_to_index(variable: str, label: str) -> bool:
        nonlocal labelled
        if (variable, label) not in maps_cover:
            if labelled is None:
                labelled = _labelled_variables(query)
            places = [place for place in labelled.get(variable, []) if label in place.labels]
            maps_cover[(variable, label)] = (
                bool(places)
                and len(places) >= steps_of[(variable, label)]
                and all(covered(label, place.keys) for place in places)
            )
        return maps_cover[(variable, label)]

    inferred: list[PlanOperator] = []
    for operator, scan in zip(operators, scanned, strict=True):
        if scan is not None:
            variable, labels = scan
            filtered = _equality_filter_properties(variable, operator.filter)
            if any(covered(label, filtered) or tied_to_index(variable, label) for label in labels):
                operator = replace(operator, operator_type="NodeIndexSeek")
        inferred.append(operator)
    return inferred


# --- The LIMIT ArcadeDB's estimates ignore ------------------------------------------

# Steps that pass each row on as it arrives, one row out for one row in.
_ONE_TO_ONE_STEP = re.compile(r"^(?:PROJECT RETURN|FINAL PROJECTION)\b")
_WITH_STEP = re.compile(r"^WITH\b(?P<body>.*?)(?:\s+SKIP\s+(?P<skip>\d+))?(?:\s+LIMIT\s+(?P<limit>\d+))?$")
_SKIP_STEP = re.compile(r"^SKIP\s+(?P<rows>\d+)$")
_LIMIT_STEP = re.compile(r"^LIMIT\s+(?P<rows>\d+)$")
# What makes a projection read more rows than it passes on.
_NOT_ONE_TO_ONE = re.compile(
    r"\b(?:DISTINCT|WHERE|ORDER\s+BY)\b|\b(?:count|collect|sum|avg|min|max|stdev\w*|percentile\w*)\s*\(",
    re.IGNORECASE,
)


def _step_text(operator: PlanOperator) -> str:
    return f"{operator.operator_type} {operator.details or ''}".strip()


def _constrained_in_query(variable: str, query: str) -> bool:
    """Whether a node pattern for ``variable`` carries a property map or an inline WHERE."""
    pattern = re.compile(rf"\(\s*{re.escape(variable)}(?![\w`])[^()]*?(?:\{{|\bWHERE\b)", re.IGNORECASE)
    return pattern.search(masked_cypher(query)) is not None


def _limit_reached(steps: list[PlanOperator]) -> int | None:
    """The rows read before the LIMIT the steps lead to, or None if a step may need more."""
    skipped = 0
    for step in steps:
        text = _step_text(step)
        if limit := _LIMIT_STEP.match(text):
            return skipped + int(limit.group("rows"))
        if skip := _SKIP_STEP.match(text):
            skipped += int(skip.group("rows"))
        elif with_step := _WITH_STEP.match(text):
            if _NOT_ONE_TO_ONE.search(with_step.group("body")):
                return None
            skipped += int(with_step.group("skip") or 0)
            if with_step.group("limit"):
                return skipped + int(with_step.group("limit"))
        elif not _ONE_TO_ONE_STEP.match(text) or _NOT_ONE_TO_ONE.search(text):
            return None
    return None


def bound_scans_by_limit(operators: list[PlanOperator], query: str) -> list[PlanOperator]:
    """Size the scans of an ArcadeDB plan that a LIMIT stops early by that LIMIT.

    ArcadeDB streams a scan into the steps after it, so a scan whose rows reach a
    literal LIMIT one for one stops after SKIP + LIMIT rows, though its estimate
    is the whole label. A scan is bounded only when it is the first step of its
    branch, reads one label or all nodes, has no folded filter and no property
    map or inline WHERE in the query, and every step before the LIMIT is a plain
    projection, a WITH without DISTINCT, WHERE, ORDER BY or aggregation, or a
    SKIP. Anything else keeps its estimate.
    """
    bounded = list(operators)
    branches: dict[int, list[int]] = {}
    for position, operator in enumerate(operators):
        branches.setdefault(operator.branch, []).append(position)
    for positions in branches.values():
        first = operators[positions[0]]
        if not first.is_unindexed_scan or first.filter:
            continue
        pattern = str(first.details or "")
        variable = re.match(_NAME, pattern.strip())
        if "{" in pattern or len(_LABEL_NAME.findall(pattern)) > 1 or variable is None:
            continue
        if _constrained_in_query(variable.group(0), query):
            continue
        rows = _limit_reached([operators[position] for position in positions[1:]])
        if rows is not None and (first.estimated_rows is None or rows < first.estimated_rows):
            bounded[positions[0]] = replace(first, estimated_rows=float(rows))
    return bounded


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
    if any(is_cartesian_product_warning(warning) for warning in server_warnings):
        return []
    if any(operator.operator_type == "CartesianProduct" for operator in operators):
        return [CARTESIAN_PRODUCT_WARNING]
    return []


def is_cartesian_product_warning(warning: str) -> bool:
    """Whether a performance warning is about a cartesian product, from the server or derived."""
    return "cartesian product" in warning.lower()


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
