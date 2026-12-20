import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Literal, cast

import neo4j.exceptions
from neo4j import AsyncGraphDatabase, AsyncTransaction, Driver, GraphDatabase, Query, Record

from reporting import settings
from reporting.schema.reporting_config import ScheduledQueryWatchScan
from reporting.services import graph_engine
from reporting.services.payload_bounds import json_size_bytes

logger = logging.getLogger(__name__)

_ASYNC_CLIENT_CACHE: neo4j.AsyncDriver | None = None
_SYNC_CLIENT_CACHE: Driver | None = None


class _TTLCache[T]:
    """One process-wide value, kept for ``GRAPH_SCHEMA_CACHE_TTL_SECONDS`` and loaded by one caller at a time."""

    def __init__(self) -> None:
        self._entry: tuple[float, T] | None = None
        self._lock = asyncio.Lock()

    def fresh(self) -> T | None:
        ttl = max(0, settings.GRAPH_SCHEMA_CACHE_TTL_SECONDS)
        entry = self._entry
        if entry is not None and time.monotonic() - entry[0] < ttl:
            return entry[1]
        return None

    async def get(self, load: Callable[[], Awaitable[T]]) -> T:
        if not max(0, settings.GRAPH_SCHEMA_CACHE_TTL_SECONDS):
            return await load()
        if (value := self.fresh()) is not None:
            return value
        # Single-flight: a cold cache under concurrent workers would otherwise
        # fire one load per caller, which is the stampede this exists to stop.
        async with self._lock:
            if (value := self.fresh()) is not None:
                return value
            value = await load()
            self._entry = (time.monotonic(), value)
            return value

    def clear(self) -> None:
        self._entry = None


_SCHEMA_CACHE: _TTLCache[dict[str, Any]] = _TTLCache()
_INDEX_CACHE: _TTLCache[list[dict[str, Any]]] = _TTLCache()
_FUNCTION_CACHE: _TTLCache[frozenset[str]] = _TTLCache()
_NAME_CACHE: _TTLCache[dict[str, list[str]]] = _TTLCache()


def driver_pool_options() -> dict[str, Any]:
    """The connection-pool options every Seizu driver for the graph is built with."""
    liveness = settings.NEO4J_LIVENESS_CHECK_TIMEOUT
    return {
        "max_connection_lifetime": settings.NEO4J_MAX_CONNECTION_LIFETIME,
        "liveness_check_timeout": liveness if liveness >= 0 else None,
        "connection_timeout": settings.NEO4J_CONNECTION_TIMEOUT,
    }


def _get_async_neo4j_client() -> neo4j.AsyncDriver:
    global _ASYNC_CLIENT_CACHE
    if _ASYNC_CLIENT_CACHE is None:
        neo4j_auth = None
        if settings.NEO4J_USER or settings.NEO4J_PASSWORD:
            neo4j_auth = (settings.NEO4J_USER, settings.NEO4J_PASSWORD)
        _ASYNC_CLIENT_CACHE = AsyncGraphDatabase.driver(
            settings.NEO4J_URI,
            auth=neo4j_auth,
            **driver_pool_options(),
            notifications_min_severity=cast(
                Literal["OFF", "WARNING", "INFORMATION"],
                settings.NEO4J_NOTIFICATIONS_MIN_SEVERITY,
            ),
        )
    return _ASYNC_CLIENT_CACHE


def _get_sync_neo4j_client() -> Driver:
    """Return a synchronous Neo4j driver — used only by CyVer validators."""
    global _SYNC_CLIENT_CACHE
    if _SYNC_CLIENT_CACHE is None:
        neo4j_auth = None
        if settings.NEO4J_USER or settings.NEO4J_PASSWORD:
            neo4j_auth = (settings.NEO4J_USER, settings.NEO4J_PASSWORD)
        _SYNC_CLIENT_CACHE = GraphDatabase.driver(
            settings.NEO4J_URI,
            auth=neo4j_auth,
            **driver_pool_options(),
            notifications_min_severity=cast(
                Literal["OFF", "WARNING", "INFORMATION"],
                settings.NEO4J_NOTIFICATIONS_MIN_SEVERITY,
            ),
        )
    return _SYNC_CLIENT_CACHE


def _read_session(driver: neo4j.AsyncDriver) -> neo4j.AsyncSession:
    """A session in read access mode, which routes its queries to a cluster's readers.

    The mode is not access control, and a server need not refuse a write sent in
    it: the validator and a read-only database user are what hold Seizu's
    queries to reads (WF-019).
    """
    return driver.session(default_access_mode=neo4j.READ_ACCESS)


async def check_engine_at_startup() -> None:
    """Refuse to start on a GRAPH_DB_ENGINE that is invalid, or not the server's."""
    graph_engine.configured_engine()
    await graph_engine.check_at_startup(_get_async_neo4j_client(), settings.NEO4J_URI)


async def get_verified_async_client() -> neo4j.AsyncDriver:
    """The query driver, once its server is known to be the configured engine."""
    driver = _get_async_neo4j_client()
    await graph_engine.ensure_verified(driver, settings.NEO4J_URI)
    return driver


async def run_query(cypher: str, parameters: dict = None) -> list[Record]:
    results = []
    driver = await get_verified_async_client()
    async with _read_session(driver) as session:
        # The transaction timeout must travel as part of the Query object — the
        # driver's session.run() has no `timeout` kwarg, so passing one was
        # silently sent as a query parameter (`$timeout`) and NOT enforced,
        # leaving heavy/unindexed queries to run unbounded. Wrapped here, the
        # server terminates the transaction after NEO4J_QUERY_TIMEOUT seconds.
        query = Query(cypher, timeout=settings.NEO4J_QUERY_TIMEOUT)
        query_results = await session.run(query, parameters=parameters)
        async for result in query_results:
            results.append(result)
    return results


async def explain_query(cypher: str) -> dict[str, Any]:
    """Return Neo4j's query plan for ``EXPLAIN <cypher>`` without executing it.

    EXPLAIN produces the plan only — it never runs the query (unlike PROFILE).
    Callers must validate *cypher* first (so disallowed constructs are rejected
    before it reaches the planner) and pass a bare query: the validator rejects a
    leading EXPLAIN/PROFILE, so prefixing EXPLAIN here is always plan-only.
    """
    driver = await get_verified_async_client()
    async with _read_session(driver) as session:
        query = Query(f"EXPLAIN {cypher}", timeout=settings.NEO4J_QUERY_TIMEOUT)
        result = await session.run(query)
        summary = await result.consume()
    return summary.plan or {}


_LABELS_QUERY = "CALL db.labels() YIELD label RETURN label ORDER BY label"
_RELS_QUERY = "CALL db.relationshipTypes() YIELD relationshipType RETURN relationshipType AS type ORDER BY type"
_INDEXES_QUERY = "SHOW INDEXES YIELD name, type, entityType, labelsOrTypes, properties, state ORDER BY name"


async def _fetch_indexes() -> list[dict[str, Any]]:
    try:
        results = await run_query(_INDEXES_QUERY)
    except neo4j.exceptions.Neo4jError:
        # SHOW INDEXES needs catalog privileges (and a recent Neo4j); degrade to
        # an empty list rather than failing the whole schema fetch.
        logger.warning("SHOW INDEXES failed; returning schema without indexes", exc_info=True)
        return []
    return [
        {
            "name": str(record["name"]),
            "type": str(record["type"]),
            "entity_type": str(record["entityType"]),
            "labels_or_types": [str(value) for value in (record["labelsOrTypes"] or [])],
            "properties": [str(value) for value in (record["properties"] or [])],
            "state": str(record["state"]),
        }
        for record in results
    ]


async def _fetch_graph_schema_uncached() -> dict[str, Any]:
    labels = await run_query(_LABELS_QUERY)
    rels = await run_query(_RELS_QUERY)
    engine = graph_engine.configured_engine()
    property_keys: set[str] = set()
    for props_query in graph_engine.property_key_queries(engine):
        property_keys.update(str(record["key"]) for record in await run_query(props_query))
    indexes = await _fetch_indexes()
    schema: dict[str, Any] = {
        "engine": engine.value,
        "labels": [str(record["label"]) for record in labels],
        "relationship_types": [str(record["type"]) for record in rels],
        "property_keys": sorted(property_keys),
        "indexes": indexes,
    }
    if note := graph_engine.dialect_note(engine):
        schema["dialect"] = note
    return schema


def reset_graph_schema_cache() -> None:
    """Drop the cached schema, indexes and function names. For tests and for callers that just changed them."""
    _SCHEMA_CACHE.clear()
    _INDEX_CACHE.clear()
    _FUNCTION_CACHE.clear()
    _NAME_CACHE.clear()


def cached_graph_schema() -> dict[str, Any] | None:
    """The schema :func:`fetch_graph_schema` cached, while it is fresh; never reads the graph."""
    return _SCHEMA_CACHE.fresh()


async def _fetch_label_and_type_names() -> dict[str, list[str]]:
    labels = await run_query(_LABELS_QUERY)
    rels = await run_query(_RELS_QUERY)
    return {
        "labels": [str(record["label"]) for record in labels],
        "relationship_types": [str(record["type"]) for record in rels],
    }


async def fetch_label_and_type_names() -> dict[str, list[str]]:
    """The graph's labels and relationship types, without the property keys the full schema reads.

    A fresh cached schema answers it; otherwise it is cached on its own, for
    the same TTL, like :func:`fetch_indexes`.
    """
    if (schema := _SCHEMA_CACHE.fresh()) is not None:
        return {
            "labels": list(schema.get("labels") or []),
            "relationship_types": list(schema.get("relationship_types") or []),
        }
    return await _NAME_CACHE.get(_fetch_label_and_type_names)


_FUNCTIONS_QUERY = "SHOW FUNCTIONS YIELD name RETURN name"


async def _fetch_function_names() -> frozenset[str]:
    return frozenset(str(record["name"]) for record in await run_query(_FUNCTIONS_QUERY))


async def fetch_function_names() -> frozenset[str]:
    """The names of the functions the server has, cached like the schema.

    A server-side catalog query, like ``SHOW INDEXES``: the validator blocks
    ``SHOW`` in user queries.
    """
    return await _FUNCTION_CACHE.get(_fetch_function_names)


async def fetch_indexes() -> list[dict[str, Any]]:
    """The graph's indexes, as :func:`fetch_graph_schema` lists them, without its other introspection.

    For callers that need only the indexes, such as the MCP query guard: the
    property-key procedures can read every node in the graph. A fresh cached
    schema answers it; otherwise it is cached on its own, for the same TTL.
    """
    if (schema := _SCHEMA_CACHE.fresh()) is not None:
        return cast(list[dict[str, Any]], schema.get("indexes") or [])
    return await _INDEX_CACHE.get(_fetch_indexes)


async def fetch_graph_schema() -> dict[str, Any]:
    """Introspect the graph: node labels, relationship types, property keys, indexes.

    Also names the engine, with a note on its Cypher dialect where it differs
    from Neo4j's, for whoever writes queries from it.

    Runs privileged catalog queries (incl. SHOW INDEXES) directly — the user query
    validator intentionally blocks these for ad-hoc user queries, so they are only
    reachable through this server-side path. Shared by the schema route and the
    graph__schema built-in tool.

    Cached process-wide for ``GRAPH_SCHEMA_CACHE_TTL_SECONDS``. Four catalog
    queries per call is cheap once and expensive in a loop: an agent exploring
    the graph re-introspects constantly (one observed chat step called this 73
    times, ~292 round trips, because each sandbox delegation starts a fresh
    subagent that knows nothing). The TTL, not invalidation, is what bounds
    staleness after a sync adds a label.

    **Why one cache is safe to share across users and sessions.** The result is
    graph-wide, not per-caller: this takes no user or database argument, and
    every query runs as the single service account in ``NEO4J_USER`` — so the
    schema returned is already identical for every caller, and the cache holds
    nothing one user could not have fetched itself. Authorization happens
    strictly above this: the ``/api/v1/graph/schema`` route and the
    ``graph__schema`` built-in each require ``query:execute`` before calling
    here (the sandbox subagent reaches it only through the built-in, with its
    delegating user's permissions), so a caller without the permission is
    refused whether or not a value is cached. The content is label,
    relationship-type, property-key and index *names* — no rows, no user data.

    That reasoning depends on the schema being user-independent. Introducing
    per-user Neo4j credentials, database-per-tenant routing, or label-level
    access control would each make it false, and the cache would then need the
    scoping dimension in its key rather than a single global slot.
    """
    return await _SCHEMA_CACHE.get(_fetch_graph_schema_uncached)


async def count_nodes(label: str | None) -> int:
    """How many nodes carry ``label``, or how many nodes there are when it is None."""
    if label is None:
        cypher = "MATCH (n) RETURN count(n) AS count"
    else:
        escaped = label.replace("`", "``")
        cypher = f"MATCH (n:`{escaped}`) RETURN count(n) AS count"
    records = await run_query(cypher)
    return int(records[0]["count"]) if records else 0


async def run_query_with_retry(cypher: str, parameters: dict = None) -> list[Record]:
    attempt = 1
    while True:
        try:
            return await run_query(cypher, parameters=parameters)
        except neo4j.exceptions.ServiceUnavailable:
            logger.debug("Unable to connect to neo4j, retrying...")
            if attempt >= 5:
                raise
        attempt = attempt + 1


async def run_query_bounded_with_retry(
    cypher: str,
    parameters: dict | None,
    *,
    max_rows: int,
) -> tuple[list[Record], bool]:
    """Stream at most ``max_rows`` records plus one truncation sentinel.

    Unlike :func:`run_query_with_retry`, this protects worker memory from a
    large result set. Closing the session after the sentinel discards the
    remaining records instead of materializing them in Python.
    """

    attempt = 1
    while True:
        try:
            records: list[Record] = []
            driver = await get_verified_async_client()
            async with _read_session(driver) as session:
                result = await session.run(
                    Query(cypher, timeout=settings.NEO4J_QUERY_TIMEOUT),
                    parameters=parameters,
                )
                async for record in result:
                    records.append(record)
                    if len(records) > max_rows:
                        break
            return records[:max_rows], len(records) > max_rows
        except neo4j.exceptions.ServiceUnavailable:
            logger.debug("Unable to connect to neo4j, retrying...")
            if attempt >= 5:
                raise
            attempt += 1


async def run_query_streamed(
    cypher: str,
    parameters: dict | None,
    *,
    max_rows: int | None,
    max_bytes: int | None,
    serialize: Callable[[Record], Any],
) -> tuple[list[Any], str]:
    """Stream, serializing each record, and stop at whichever bound comes first.

    Serializing inside the loop is what makes the byte bound real. Counting rows
    alone does not bound memory -- a hundred records of large maps, or a single
    ``collect()`` aggregate, blow any budget -- and applying a byte cap after
    materializing the result does not bound it either, because by then the whole
    thing is already in the process.

    A record that would not fit on its own is dropped rather than retained, so
    one enormous row cannot sit in memory alongside everything already read.
    That leaves the driver's own per-record allocation as the floor, which is
    not something this layer can do anything about.

    Returns the rows kept and which bound stopped it: ``""`` when the result was
    complete, else ``"row_limit"`` or ``"byte_limit"``. Naming the bound matters
    downstream -- a client told a byte stop was a row limit is pointed at the
    wrong remedy, and will page rather than narrow its projection.

    These bounds protect *this process*: they stop an unbounded result being
    read into memory. They are not the size of the response eventually emitted,
    which is bounded exactly by the caller once the payload is assembled.
    """
    attempt = 1
    while True:
        try:
            rows: list[Any] = []
            used = 0
            reason = ""
            driver = await get_verified_async_client()
            async with _read_session(driver) as session:
                result = await session.run(
                    Query(cypher, timeout=settings.NEO4J_QUERY_TIMEOUT),
                    parameters=parameters,
                )
                async for record in result:
                    if max_rows is not None and max_rows > 0 and len(rows) >= max_rows:
                        reason = "row_limit"
                        break
                    row = serialize(record)
                    if max_bytes is not None and max_bytes > 0:
                        size = json_size_bytes(row)
                        if used + size > max_bytes:
                            # Closing the session here discards the rest rather
                            # than reading it into memory to throw away.
                            reason = "byte_limit"
                            break
                        used += size
                    rows.append(row)
            return rows, reason
        except neo4j.exceptions.ServiceUnavailable:
            logger.debug("Unable to connect to neo4j, retrying...")
            if attempt >= 5:
                raise
            attempt += 1


async def run_tx(tx: AsyncTransaction, cypher: str, parameters: dict = None) -> list[Record]:
    results = []
    # tx.run() takes no transaction timeout — for an explicit transaction the
    # timeout is fixed when it is begun (session.begin_transaction(timeout=...)),
    # so a caller wanting a bound must set it there. Passing `timeout=` here would
    # only add a stray query parameter, never an enforced timeout.
    query_results = await tx.run(cypher, parameters=parameters)
    async for result in query_results:
        results.append(result)
    return results


async def run_tx_with_retry(tx: AsyncTransaction, cypher: str, parameters: dict = None) -> list[Record]:
    attempt = 1
    while True:
        try:
            return await run_tx(tx, cypher, parameters=parameters)
        except neo4j.exceptions.ServiceUnavailable:
            logger.debug("Unable to connect to neo4j, retrying...")
            if attempt >= 5:
                raise
        attempt = attempt + 1


async def _scan_time(scan_type: ScheduledQueryWatchScan) -> int:
    query = """
    MATCH (s:SyncMetadata)
    WHERE s.grouptype =~ ($grouptype)
          AND s.syncedtype =~ ($syncedtype)
          AND toString(s.groupid) =~ ($groupid)
    RETURN max(s.lastupdated) AS maxlastupdated
    """
    results = await run_query_with_retry(
        query,
        {
            "grouptype": scan_type.grouptype,
            "syncedtype": scan_type.syncedtype,
            "groupid": scan_type.groupid,
        },
    )
    maxlastupdated = 0
    for result in results:
        if result["maxlastupdated"] is not None:
            maxlastupdated = result["maxlastupdated"]
    return maxlastupdated


async def check_watch_scan_triggered(
    last_scheduled_at: str | None,
    watch_scans: list[ScheduledQueryWatchScan],
) -> bool:
    """Return True if any watched SyncMetadata node was updated after last_scheduled_at.

    Converts *last_scheduled_at* (ISO string or None) to Unix seconds for
    comparison with Neo4j's ``lastupdated`` field, preserving the same unit
    semantics as the previous Neo4j-based locking implementation.
    """
    if last_scheduled_at is None:
        scheduled_unix = 0
    else:
        scheduled_unix = int(datetime.fromisoformat(last_scheduled_at).timestamp())

    for scan_type in watch_scans:
        scan_time = await _scan_time(scan_type)
        logger.debug(f"scan_type: {scan_type}, scan_time: {scan_time}, scheduled: {scheduled_unix}")
        if scan_time > scheduled_unix:
            return True
    return False
