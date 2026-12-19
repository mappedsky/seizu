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
from reporting.services import graph_engine

logger = logging.getLogger(__name__)

_DRIVER: neo4j.AsyncDriver | None = None


class GraphSyncConfigurationError(Exception):
    """Graph sync's Neo4j connection settings are inconsistent; nothing was sent."""


def _uri() -> str:
    return settings.GRAPH_SYNC_NEO4J_URI or settings.NEO4J_URI


def uses_query_identity() -> bool:
    """Whether graph sync falls back to the query credentials (no dedicated user set)."""
    return not settings.GRAPH_SYNC_NEO4J_USER and not settings.GRAPH_SYNC_NEO4J_NO_AUTH


def resolve_auth() -> tuple[str, str] | None:
    """The credentials graph sync sends, chosen together with where it sends them.

    The query credentials are reused only for the query server itself: a
    different ``GRAPH_SYNC_NEO4J_URI`` must name its own user, or say explicitly
    that it needs none, so ``NEO4J_PASSWORD`` is never sent to another server.
    """
    if settings.GRAPH_SYNC_NEO4J_USER:
        return (settings.GRAPH_SYNC_NEO4J_USER, settings.GRAPH_SYNC_NEO4J_PASSWORD)
    if settings.GRAPH_SYNC_NEO4J_NO_AUTH:
        return None
    if _uri() != settings.NEO4J_URI:
        raise GraphSyncConfigurationError(
            "GRAPH_SYNC_NEO4J_URI points somewhere other than NEO4J_URI, so the query credentials are not "
            "sent there: set GRAPH_SYNC_NEO4J_USER and GRAPH_SYNC_NEO4J_PASSWORD, or GRAPH_SYNC_NEO4J_NO_AUTH=true"
        )
    if settings.NEO4J_USER or settings.NEO4J_PASSWORD:
        return (settings.NEO4J_USER, settings.NEO4J_PASSWORD)
    return None


async def _verified_driver() -> neo4j.AsyncDriver:
    """The driver, once its server is known to be the configured engine."""
    driver = _driver()
    await graph_engine.ensure_verified(driver, _uri())
    return driver


def _driver() -> neo4j.AsyncDriver:
    global _DRIVER
    if _DRIVER is None:
        auth = resolve_auth()
        if uses_query_identity():
            logger.warning(
                "graph sync: GRAPH_SYNC_NEO4J_USER is not set, so graph sync writes as the query identity "
                "(NEO4J_USER), which must then be allowed to write; see docs/root/install/graph-sync.md"
            )
        _DRIVER = AsyncGraphDatabase.driver(
            _uri(),
            auth=auth,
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

    driver = await _verified_driver()
    async with driver.session() as session:
        return await session.execute_write(work)


async def run_read(cypher: str, parameters: dict[str, Any]) -> list[Record]:
    """Read back what graph sync wrote, as the same identity."""
    driver = await _verified_driver()
    async with driver.session(default_access_mode=neo4j.READ_ACCESS) as session:
        result = await session.run(Query(cypher, timeout=settings.NEO4J_QUERY_TIMEOUT), parameters)
        return [record async for record in result]
