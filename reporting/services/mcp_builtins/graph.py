"""Built-in ``graph__*`` tools — schema discovery and ad-hoc Cypher."""

import logging
import re
from typing import Any

from reporting import settings
from reporting.authnz import CurrentUser
from reporting.authnz.permissions import Permission
from reporting.routes.query import _serialize_neo4j_value
from reporting.services import graph_engine, reporting_neo4j
from reporting.services.graph_engine import PlanOperator
from reporting.services.mcp_builtins.base import BuiltinGroup, BuiltinTool
from reporting.services.query_validator import validate_query
from reporting.services.result_limits import current_result_limits, stream_truncation

logger = logging.getLogger(__name__)

GROUP = "graph"


def _plan_operators(plan: dict[str, Any]) -> list[PlanOperator]:
    return graph_engine.plan_operators(plan, graph_engine.configured_engine())


def _unindexed_scans(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Operators in a serialized plan that enumerate nodes or relationships rather than seek an index."""
    return [operator.as_dict() for operator in _plan_operators(plan) if operator.is_unindexed_scan]


def _max_estimated_rows(plan: dict[str, Any]) -> float:
    """The largest cardinality estimate in a serialized plan; 0 when it has none."""
    return max((operator.estimated_rows or 0.0 for operator in _plan_operators(plan)), default=0.0)


# The first label of a scanned pattern such as `n:Label` or `n:`A Label`:Other`.
_SCANNED_LABEL = re.compile(r":\s*(?:`((?:[^`]|``)+)`|([A-Za-z_]\w*))")


def _label_name(match: re.Match[str]) -> str:
    quoted, bare = match.groups()
    return quoted.replace("``", "`") if quoted is not None else bare


async def _fill_scan_estimates(scans: list[dict[str, Any]]) -> None:
    """Give each scan the engine left unestimated the size of what it scans.

    ArcadeDB's fallback executor plans without estimates. A scan of every node
    is as large as the graph, and one of a label as large as that label; when
    neither can be counted the scan stays unestimated, which the guard treats
    as too large.
    """
    for scan in scans:
        if scan["estimated_rows"] is not None:
            continue
        # The pattern before any property map: `n:Label {key: value}`.
        pattern = str(scan.get("details") or "").split("{", 1)[0]
        label = _SCANNED_LABEL.search(pattern) if scan["operator_type"] != "AllNodesScan" else None
        try:
            scan["estimated_rows"] = float(await reporting_neo4j.count_nodes(_label_name(label) if label else None))
        except Exception:
            logger.warning("graph__query: could not count the nodes an unestimated scan reads", exc_info=True)


async def _handle_schema(args: dict[str, Any], current_user: CurrentUser | None) -> dict[str, Any]:
    return await reporting_neo4j.fetch_graph_schema()


async def _handle_query(args: dict[str, Any], current_user: CurrentUser | None) -> dict[str, Any]:
    cypher = str(args.get("query", "")).strip()
    if not cypher:
        return {"error": "query parameter is required"}
    validation = await validate_query(cypher)
    if validation.has_errors:
        return {"errors": validation.errors, "warnings": validation.warnings}
    unindexed_scans = _unindexed_scans(validation.plan)
    if settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED:
        await _fill_scan_estimates(unindexed_scans)
    max_estimated_rows = max(
        [_max_estimated_rows(validation.plan), *(scan["estimated_rows"] or 0.0 for scan in unindexed_scans)]
    )
    unindexed_plan_too_large = bool(unindexed_scans) and (
        settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS <= 0
        or max_estimated_rows > settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS
        or any(scan["estimated_rows"] is None for scan in unindexed_scans)
    )
    if settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED and (validation.performance_warnings or unindexed_plan_too_large):
        return {
            "error": "Query rejected because its execution plan is risky",
            "code": "query_plan_rejected",
            "unindexed_operators": unindexed_scans,
            "max_estimated_rows": max_estimated_rows,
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
        # The same operators and estimates from either engine's plan shape.
        "operators": [operator.as_dict() for operator in _plan_operators(validation.plan)],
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
