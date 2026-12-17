"""Graph sync's own Neo4j connection: the only Neo4j write path in Seizu.

Separate from :mod:`reporting.services.reporting_neo4j`, which serves the Cypher
users and agents run, so the query identity can stay read-only and graph sync
can hold the narrow write grant (WF-017). Configured by ``GRAPH_SYNC_NEO4J_*``.
"""

import logging
from typing import Any, Literal, cast

import neo4j
from neo4j import AsyncGraphDatabase, Query, Record

from reporting import settings

logger = logging.getLogger(__name__)

_DRIVER: neo4j.AsyncDriver | None = None


def uses_query_identity() -> bool:
    """Whether graph sync falls back to the query credentials (no dedicated user set)."""
    return not settings.GRAPH_SYNC_NEO4J_USER


def _driver() -> neo4j.AsyncDriver:
    global _DRIVER
    if _DRIVER is None:
        if uses_query_identity():
            logger.warning(
                "graph sync: GRAPH_SYNC_NEO4J_USER is not set, so graph sync writes as the query identity "
                "(NEO4J_USER), which must then be allowed to write; see docs/root/install/graph-sync.md"
            )
            user, password = settings.NEO4J_USER, settings.NEO4J_PASSWORD
        else:
            user, password = settings.GRAPH_SYNC_NEO4J_USER, settings.GRAPH_SYNC_NEO4J_PASSWORD
        _DRIVER = AsyncGraphDatabase.driver(
            settings.GRAPH_SYNC_NEO4J_URI or settings.NEO4J_URI,
            auth=(user, password) if user or password else None,
            max_connection_lifetime=settings.NEO4J_MAX_CONNECTION_LIFETIME,
            connection_timeout=settings.NEO4J_CONNECTION_TIMEOUT,
            notifications_min_severity=cast(
                Literal["OFF", "WARNING", "INFORMATION"], settings.NEO4J_NOTIFICATIONS_MIN_SEVERITY
            ),
        )
    return _DRIVER


async def run_write(statements: list[tuple[str, dict[str, Any]]]) -> list[list[Record]]:
    """Run ``statements`` in one write transaction: all of them commit, or none.

    The driver retries the whole transaction on transient errors.
    """

    @neo4j.unit_of_work(timeout=settings.NEO4J_QUERY_TIMEOUT)
    async def work(tx: neo4j.AsyncManagedTransaction) -> list[list[Record]]:
        results: list[list[Record]] = []
        for cypher, parameters in statements:
            result = await tx.run(cypher, parameters=parameters)
            results.append([record async for record in result])
        return results

    async with _driver().session() as session:
        return await session.execute_write(work)


async def run_read(cypher: str, parameters: dict[str, Any]) -> list[Record]:
    """Read back what graph sync wrote, as the same identity."""
    async with _driver().session(default_access_mode=neo4j.READ_ACCESS) as session:
        result = await session.run(Query(cypher, timeout=settings.NEO4J_QUERY_TIMEOUT), parameters)
        return [record async for record in result]
