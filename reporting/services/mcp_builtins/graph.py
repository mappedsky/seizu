"""Built-in ``graph__*`` tools — schema discovery and ad-hoc Cypher."""

import logging
import re
from dataclasses import replace
from typing import Any

from reporting import settings
from reporting.authnz import CurrentUser
from reporting.authnz.permissions import Permission
from reporting.routes.query import _serialize_neo4j_value
from reporting.services import graph_engine, reporting_neo4j
from reporting.services.graph_engine import GraphEngine, PlanOperator
from reporting.services.mcp_builtins.base import BuiltinGroup, BuiltinTool
from reporting.services.query_validator import validate_query
from reporting.services.result_limits import current_result_limits, stream_truncation

logger = logging.getLogger(__name__)

GROUP = "graph"


def _plan_operators(plan: dict[str, Any]) -> list[PlanOperator]:
    return graph_engine.plan_operators(plan, graph_engine.configured_engine())


async def _read_operators(plan: dict[str, Any], query: str) -> list[PlanOperator]:
    """The plan's operators as the guard judges them.

    On ArcadeDB, that reads back in the index lookups its fallback plans leave
    out, and the LIMIT its estimates ignore, as configured.
    """
    operators = _plan_operators(plan)
    if settings.MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS and graph_engine.configured_engine() is GraphEngine.ARCADEDB:
        operators = graph_engine.bound_scans_by_limit(operators, query)
    if not settings.MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS or not any(
        operator.fallback and operator.is_unindexed_scan for operator in operators
    ):
        return operators
    try:
        indexes = await reporting_neo4j.fetch_indexes()
    except Exception:
        logger.warning("graph__query: could not read the indexes a fallback plan uses", exc_info=True)
        return operators
    return graph_engine.infer_index_lookups(operators, query, graph_engine.equality_indexes(indexes))


# The first label of a scanned pattern such as `n:Label` or `n:`A Label`:Other`.
_SCANNED_LABEL = re.compile(r":\s*(?:`((?:[^`]|``)+)`|([A-Za-z_]\w*))")


def _label_name(match: re.Match[str]) -> str:
    quoted, bare = match.groups()
    return quoted.replace("``", "`") if quoted is not None else bare


async def _scanned_rows(operator: PlanOperator) -> float | None:
    """How many nodes a scan reads: all of them, or all of its label's; None when they cannot be counted."""
    # The pattern before any property map: `n:Label {key: value}`.
    pattern = str(operator.details or "").split("{", 1)[0]
    label = _SCANNED_LABEL.search(pattern) if operator.operator_type != "AllNodesScan" else None
    try:
        return float(await reporting_neo4j.count_nodes(_label_name(label) if label else None))
    except Exception:
        logger.warning("graph__query: could not count the nodes an unestimated scan reads", exc_info=True)
        return None


async def _size_scans(operators: list[PlanOperator]) -> list[PlanOperator]:
    """Give each scan the rows it reads.

    The engine's estimate stands where it has one for the scan itself. Where it
    has none (ArcadeDB's fallback executor), or its estimate counts what a
    filter folded into the scan keeps (ArcadeDB's optimizer), the scan reads its
    whole label, which is counted. A scan that cannot be counted stays
    unestimated, which the guard treats as too large (GE-003).
    """
    sized: list[PlanOperator] = []
    for operator in operators:
        if operator.is_unindexed_scan and (operator.estimated_rows is None or operator.filter is not None):
            operator = replace(operator, estimated_rows=await _scanned_rows(operator))
        sized.append(operator)
    return sized


def _child_links(operators: list[PlanOperator]) -> list[list[int]]:
    """Per position, the positions of the operators that feed it directly: those one level deeper beneath it.

    Operators are listed parent first, so one pass with a stack of open ancestors finds them all.
    """
    children: list[list[int]] = [[] for _ in operators]
    ancestors: list[int] = []
    for position, operator in enumerate(operators):
        while ancestors and operators[ancestors[-1]].depth >= operator.depth:
            ancestors.pop()
        if ancestors and operators[ancestors[-1]].depth == operator.depth - 1:
            children[ancestors[-1]].append(position)
        ancestors.append(position)
    return children


# Steps that pass on at most the rows they are fed, so that above a cartesian
# product their estimate is the product's.
_PASSES_ROWS_ON = frozenset(
    {
        "Aggregation",
        "CacheProperties",
        "Distinct",
        "Eager",
        "EagerAggregation",
        "EmptyResult",
        "Filter",
        "Limit",
        "OrderedAggregation",
        "OrderedDistinct",
        "PartialSort",
        "PartialTop",
        "ProduceResults",
        "Projection",
        "Skip",
        "Sort",
        "Top",
    }
)


def _product_estimates(operators: list[PlanOperator], children: list[list[int]]) -> set[int]:
    """The positions whose estimate is a cartesian product's rows: the product, and the steps that pass them on.

    The cartesian product rule judges those rows, whatever its policy; the row
    limit for unindexed plans judges every other estimate.
    """
    owned: set[int] = set()
    # Operators are listed parent first, so walking backwards meets children first.
    for index in reversed(range(len(operators))):
        operator = operators[index]
        fed_by = children[index]
        if operator.operator_type == "CartesianProduct" or (
            operator.operator_type in _PASSES_ROWS_ON and fed_by and all(child in owned for child in fed_by)
        ):
            owned.add(index)
    return owned


def _input_rows(operators: list[PlanOperator], children: list[list[int]]) -> list[tuple[float | None, bool]]:
    """Per position, the rows the scans under it feed it, and whether there is any such scan.

    A cartesian product multiplies its inputs; any other operator passes on its
    largest input. A non-index scan contributes the rows it reads, and anything
    else, an index lookup included, one row. None when a scan is unsized.
    """
    found: list[tuple[float | None, bool]] = [(None, False)] * len(operators)
    # Walking backwards meets every operator's children before it.
    for index in reversed(range(len(operators))):
        operator = operators[index]
        inputs = [found[child] for child in children[index]]
        any_scan = operator.is_unindexed_scan or any(has_scan for _, has_scan in inputs)
        sizes = [rows for rows, _ in inputs]
        if operator.is_unindexed_scan:
            sizes.append(operator.estimated_rows)
        if None in sizes:
            found[index] = (None, any_scan)
            continue
        known = [rows for rows in sizes if rows is not None]
        if operator.operator_type == "CartesianProduct":
            product = 1.0
            for rows in known:
                product *= max(rows, 1.0)
            found[index] = (product, any_scan)
        else:
            found[index] = (max([1.0, *known]), any_scan)
    return found


def _too_many(rows: float | None) -> bool:
    limit = settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS
    return rows is None or limit <= 0 or rows > limit


def _cartesian_rejections(
    operators: list[PlanOperator], children: list[list[int]], warnings: list[str]
) -> list[dict[str, Any]]:
    """The cartesian products MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS refuses, each with the rows its scans feed it."""
    policy = settings.MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS
    if policy == settings.CartesianProductPolicy.ALLOW:
        return []
    rejected: list[dict[str, Any]] = []
    fed = _input_rows(operators, children) if any(op.operator_type == "CartesianProduct" for op in operators) else []
    for index, operator in enumerate(operators):
        if operator.operator_type != "CartesianProduct":
            continue
        rows, any_scan = fed[index]
        if policy == settings.CartesianProductPolicy.REJECT or (any_scan and _too_many(rows)):
            rejected.append({"details": operator.details, "scanned_rows_product": rows})
    if (
        not rejected
        and policy == settings.CartesianProductPolicy.REJECT
        and any(graph_engine.is_cartesian_product_warning(warning) for warning in warnings)
    ):
        rejected.append({"details": None, "scanned_rows_product": None})
    return rejected


async def _handle_schema(args: dict[str, Any], current_user: CurrentUser | None) -> dict[str, Any]:
    return await reporting_neo4j.fetch_graph_schema()


async def _handle_query(args: dict[str, Any], current_user: CurrentUser | None) -> dict[str, Any]:
    cypher = str(args.get("query", "")).strip()
    if not cypher:
        return {"error": "query parameter is required"}
    validation = await validate_query(cypher)
    if validation.has_errors:
        return {"errors": validation.errors, "warnings": validation.warnings}
    if settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED:
        operators = await _size_scans(await _read_operators(validation.plan, cypher))
        unindexed_scans = [operator for operator in operators if operator.is_unindexed_scan]
        # A cartesian product's rows are judged by its own rule below.
        children = _child_links(operators)
        product_estimates = _product_estimates(operators, children)
        max_estimated_rows = max(
            [0.0]
            + [
                operator.estimated_rows or 0.0
                for position, operator in enumerate(operators)
                if position not in product_estimates
            ]
        )
        unindexed_plan_too_large = bool(unindexed_scans) and (
            _too_many(max_estimated_rows) or any(scan.estimated_rows is None for scan in unindexed_scans)
        )
        cartesian_products = _cartesian_rejections(operators, children, validation.performance_warnings)
        other_warnings = [
            warning
            for warning in validation.performance_warnings
            if not graph_engine.is_cartesian_product_warning(warning)
        ]
        if other_warnings or unindexed_plan_too_large or cartesian_products:
            return {
                "error": "Query rejected because its execution plan is risky",
                "code": "query_plan_rejected",
                "unindexed_operators": [scan.as_dict() for scan in unindexed_scans],
                "max_estimated_rows": max_estimated_rows,
                "cartesian_products": cartesian_products,
                "performance_warnings": validation.performance_warnings,
                "plan": validation.plan,
                "warnings": validation.warnings,
            }
    # Stream and serialize under the caller's bounds rather than fetching
    # everything and trimming after. An unbounded MATCH is fast to issue and can
    # materialize the graph in worker memory before any limit is consulted.
    limits = current_result_limits()
    serialized, stopped_by = await reporting_neo4j.run_query_streamed(
        cypher,
        None,
        max_rows=limits.max_rows,
        max_bytes=limits.max_bytes,
        serialize=lambda record: {key: _serialize_neo4j_value(value) for key, value in record.items()},
    )
    payload: dict[str, Any] = {"results": serialized, "warnings": validation.warnings}
    if stopped_by:
        # The same shape every other truncation reports, so a later byte-bound
        # pass has a lower bound to carry rather than a length it might mistake
        # for a total -- and so clients see one contract, not three.
        payload |= stream_truncation(stopped_by, serialized, limits).fields()
    return payload


async def _handle_validate_query(args: dict[str, Any], current_user: CurrentUser | None) -> dict[str, Any]:
    cypher = str(args.get("query", "")).strip()
    if not cypher:
        return {"error": "query parameter is required"}
    validation = await validate_query(cypher)
    return {
        "valid": not validation.has_errors,
        "errors": validation.errors,
        "warnings": validation.warnings,
    }


async def _handle_explain(args: dict[str, Any], current_user: CurrentUser | None) -> dict[str, Any]:
    cypher = str(args.get("query", "")).strip()
    if not cypher:
        return {"error": "query parameter is required"}
    # Validation already ran EXPLAIN and retained its result, so returning that
    # plan applies the graph__query guards without planning the query twice.
    validation = await validate_query(cypher)
    if validation.has_errors:
        return {"errors": validation.errors, "warnings": validation.warnings}
    return {
        "plan": validation.plan,
        # The same operators and estimates from either engine's plan shape,
        # with the index lookups a fallback plan leaves out read back in.
        "operators": [operator.as_dict() for operator in await _read_operators(validation.plan, cypher)],
        "warnings": validation.warnings,
    }


GROUP_DEF = BuiltinGroup(
    name=GROUP,
    tools=[
        BuiltinTool(
            name="graph__schema",
            group=GROUP,
            description=(
                "Returns the available node labels, relationship types, property keys, and indexes "
                "(name, type, entity type, labels/types, properties, state) in the graph database, and which "
                "engine it is (neo4j or arcadedb), with a note on its Cypher dialect when it is not Neo4j. "
                "Use the indexes to write queries that match on indexed labels/properties instead of "
                "scanning the whole graph."
            ),
            input_schema={"type": "object", "properties": {}},
            required_permissions=[Permission.QUERY_EXECUTE.value],
            handler=_handle_schema,
        ),
        BuiltinTool(
            name="graph__query",
            group=GROUP,
            description=(
                "Execute an ad-hoc read-only Cypher query against the "
                "graph database. The query is validated and planned before execution — "
                "write operations are not permitted, and risky unindexed plans are rejected by default. "
                "A rejected unindexed query returns its EXPLAIN plan so it can be rewritten."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "A read-only Cypher query to execute.",
                    }
                },
                "required": ["query"],
            },
            required_permissions=[Permission.QUERY_EXECUTE.value],
            handler=_handle_query,
            collection_key="results",
        ),
        BuiltinTool(
            name="graph__validate_query",
            group=GROUP,
            description=(
                "Validate a read-only Cypher query without executing it. Returns "
                "{valid, errors, warnings}: errors block (write operations, disallowed "
                "procedures, syntax), warnings do not. Use this to check a query before "
                "saving it as a toolset tool — toolset tools reject write/invalid Cypher, "
                "so validating first lets you fix issues before the (mutating) create call."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "A read-only Cypher query to validate.",
                    }
                },
                "required": ["query"],
            },
            required_permissions=[Permission.QUERY_EXECUTE.value],
            handler=_handle_validate_query,
        ),
        BuiltinTool(
            name="graph__explain",
            group=GROUP,
            description=(
                "Return the graph database's execution plan for a read-only Cypher query without running it. "
                "The query is validated with the same EXPLAIN used by graph__query (writes and disallowed "
                "procedures are rejected), and the retained planner result is returned as "
                "{plan, operators, warnings}, where operators lists each plan operator with its estimated rows in one "
                "shape for either engine. Use the plan (operator types, estimated rows, index usage) to check "
                "that a query hits indexes and avoids full scans before saving or running it."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "A read-only Cypher query to plan with EXPLAIN.",
                    }
                },
                "required": ["query"],
            },
            required_permissions=[Permission.QUERY_EXECUTE.value],
            handler=_handle_explain,
        ),
    ],
)
