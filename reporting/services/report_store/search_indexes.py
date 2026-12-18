"""The indexes behind searching records other than reports, kept by a background task.

Each searched table has a stored ``search_vector`` (migration ``0022``) that a
trigger keeps current on writes. This module fills it for rows written before
that trigger existed, in small batches, then builds its GIN index; and builds
autocomplete's ``pg_trgm`` index on each table's lowercased name when the
extension can be installed (STO-020, STO-021).

It runs after startup, never in it: indexes are built with ``CREATE INDEX
CONCURRENTLY``, which blocks no reads or writes but can take long on a large
table. Every failure, a timeout included, is logged and retried later.

Imports nothing from the store.
"""

import asyncio
import logging
from collections.abc import Sequence

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

#: Text search configuration and bounds of the stored vector; must equal the
#: migration's (``0022_resource_search_vectors``) and ``sql.REPORT_SEARCH_CONFIG``.
SEARCH_CONFIG = "english"
#: How much of a name and of a description is searched. Bounds the vector far
#: below PostgreSQL's 1 MB tsvector limit whatever the API stored; the stored
#: text is untouched.
NAME_CHARS = 1_000
TEXT_CHARS = 20_000

#: Table -> (name column, description column or None) of each full-text
#: searched table. Must match ``resource_search.SOURCES``; a test holds them.
SEARCH_COLUMNS: dict[str, tuple[str, str | None]] = {
    "spaces": ("name", "description"),
    "subspaces": ("name", None),
    "scheduled_queries": ("name", None),
    "toolsets": ("name", "description"),
    "tools": ("name", "description"),
    "plugins": ("name", "description"),
    "plugin_skills": ("title", "description"),
    "scheduled_chats": ("name", "prompt"),
}

#: Each searched table's primary key, which the backfill walks in order.
SEARCH_KEYS: dict[str, tuple[str, ...]] = {
    "spaces": ("space_id",),
    "subspaces": ("subspace_id",),
    "scheduled_queries": ("scheduled_query_id",),
    "toolsets": ("toolset_id",),
    "tools": ("tool_id",),
    "plugins": ("plugin_id",),
    "plugin_skills": ("plugin_id", "skill_id"),
    "scheduled_chats": ("scheduled_chat_id",),
}

#: Table -> the name column autocomplete matches: every searched table, and reports.
NAME_COLUMNS: dict[str, str] = {
    "reports": "name",
    **{table: name for table, (name, _) in SEARCH_COLUMNS.items()},
}

ENABLE_HINT = (
    "Autocomplete scans names instead of using an index: the pg_trgm extension is not installed and "
    "Seizu's database user may not install it. Run CREATE EXTENSION pg_trgm; in Seizu's database "
    "(or grant that user CREATE on it) and restart Seizu to add the indexes."
)

#: Rows given a vector per statement while filling a table.
BACKFILL_BATCH = 500
#: How long one statement may wait for a lock, or a concurrent build for older
#: transactions, before giving up until the next attempt.
_LOCK_TIMEOUT = "30s"
#: Between attempts while something is left to do.
RETRY_SECONDS = 600.0

#: SQLSTATEs meaning ``pg_trgm`` cannot be installed here, as opposed to could
#: not be just now: permission denied, not available (PostgreSQL 15 and later),
#: no control file (before 15).
_EXTENSION_UNAVAILABLE = frozenset({"42501", "0A000", "58P01"})

#: Failures that leave the work for the next attempt: the database refusing or
#: timing out, and the driver timing out or losing its connection.
_RETRYABLE = (DBAPIError, TimeoutError, OSError)


def search_index(table: str) -> str:
    return f"ix_{table}_search_vector"


def trigram_index(table: str) -> str:
    return f"ix_{table}_name_trgm"


async def maintain_search_indexes(engine: AsyncEngine, retry_seconds: float = RETRY_SECONDS) -> None:
    """Run :func:`ensure_search_indexes` until it completes, waiting ``retry_seconds`` between attempts.

    Meant as a background task: it returns once everything is in place, and
    raises only ``CancelledError``.
    """
    while not await ensure_search_indexes(engine):
        await asyncio.sleep(retry_seconds)


async def ensure_search_indexes(engine: AsyncEngine) -> bool:
    """Fill missing vectors and build any missing or invalid search index; True when nothing is left.

    Never raises for a database or driver failure: that work is left for the
    next attempt. ``engine`` should not impose a command timeout, which would
    cut a long build short.
    """
    if engine.dialect.name != "postgresql":
        return True
    try:
        async with engine.connect() as connection:
            autocommit = await connection.execution_options(isolation_level="AUTOCOMMIT")
            return await autocommit.run_sync(_ensure)
    except _RETRYABLE as exc:
        logger.warning(
            "Could not finish the search indexes; searches may scan until a later attempt does",
            extra={"reason": _reason(exc)},
        )
        return False


def _reason(exc: BaseException) -> str:
    return str(exc.orig) if isinstance(exc, DBAPIError) else type(exc).__name__


def _ensure(connection: Connection) -> bool:
    # One process works; the others try again later. Never wait for the lock:
    # a concurrent build waits for every older transaction to end, and a
    # process waiting here would be one, so the two would deadlock.
    lock = text("SELECT pg_try_advisory_lock(hashtext('seizu-search-indexes:' || current_schema()))")
    unlock = text("SELECT pg_advisory_unlock(hashtext('seizu-search-indexes:' || current_schema()))")
    if not connection.execute(lock).scalar():
        return False
    try:
        connection.execute(text(f"SET lock_timeout = '{_LOCK_TIMEOUT}'"))
        tables = {
            row[0]
            for row in connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"))
        }
        indexes = _indexes(connection)
        complete = True
        for table in SEARCH_COLUMNS:
            if table not in tables:
                continue
            # Built even while rows are left to fill: they are indexed as filled.
            filled = _backfill(connection, table)
            built = _build(connection, indexes, search_index(table), table, "USING gin (search_vector)")
            complete = complete and filled and built
        try:
            opclass = _trigram_opclass(connection)
        except _RETRYABLE as exc:
            logger.warning(
                "Could not set up pg_trgm for autocomplete's indexes; retried later", extra={"reason": _reason(exc)}
            )
            return False
        if opclass is not None:
            for table, column in NAME_COLUMNS.items():
                if table in tables:
                    complete &= _build(
                        connection, indexes, trigram_index(table), table, f"USING gin (lower({column}) {opclass})"
                    )
        return complete
    finally:
        connection.execute(text("RESET lock_timeout"))
        connection.execute(unlock)


def _indexes(connection: Connection) -> dict[str, bool]:
    """Each index in the schema, and whether it is usable; a failed concurrent build leaves an invalid one."""
    rows = connection.execute(
        text(
            "SELECT c.relname, i.indisvalid FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = current_schema()"
        )
    )
    return {row[0]: row[1] for row in rows}


def _backfill(connection: Connection, table: str) -> bool:
    """Give each row of ``table`` without a vector one, a batch per statement; False if any is left.

    Rows another transaction holds locked are skipped rather than waited for,
    and left for the next attempt.
    """
    name, description = SEARCH_COLUMNS[table]
    keys = SEARCH_KEYS[table]
    empty = text(f"SELECT count(*) FROM {table} WHERE search_vector IS NULL")
    if not connection.execute(empty).scalar():
        return True
    key_list = ", ".join(keys)
    text_value = f"t.{description}" if description else "NULL"
    after: Sequence[object] | None = None
    filled = 0
    try:
        while True:
            # Walked in key order, so each batch reads on from the last.
            later = "" if after is None else f"AND ({key_list}) > ({', '.join(f':k{i}' for i in range(len(keys)))})"
            statement = text(
                f"WITH batch AS (SELECT {key_list} FROM {table} WHERE search_vector IS NULL {later} "
                f"ORDER BY {key_list} LIMIT :size FOR UPDATE SKIP LOCKED), "
                f"filled AS (UPDATE {table} t SET search_vector = seizu_search_vector(t.{name}, {text_value}) "
                f"FROM batch WHERE {' AND '.join(f't.{k} = batch.{k}' for k in keys)} "
                f"AND t.search_vector IS NULL RETURNING 1) "
                f"SELECT (SELECT count(*) FROM filled), {key_list} FROM batch ORDER BY {key_list} DESC LIMIT 1"
            ).bindparams(bindparam("size", BACKFILL_BATCH))
            params = {} if after is None else {f"k{i}": value for i, value in enumerate(after)}
            last = connection.execute(statement, params).first()
            if last is None:
                break
            filled += int(last[0])
            after = tuple(last[1:])
        left = int(connection.execute(empty).scalar() or 0)
    except _RETRYABLE as exc:
        logger.warning("Could not fill search vectors of %s; retried later", table, extra={"reason": _reason(exc)})
        return False
    if left:
        logger.info(
            "Filled search vectors of %s; rows in use are retried later", table, extra={"rows": filled, "left": left}
        )
        return False
    logger.info("Filled search vectors of %s", table, extra={"rows": filled})
    return True


def _trigram_opclass(connection: Connection) -> str | None:
    """``pg_trgm``'s GIN operator class, installing the extension if allowed; None if it cannot be.

    Raises any other failure, which is worth retrying.
    """
    # The raw name, quoted once below: regnamespace::text would quote it already.
    find = text(
        "SELECT quote_ident(n.nspname) || '.gin_trgm_ops' FROM pg_extension e "
        "JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'pg_trgm'"
    )
    opclass = connection.execute(find).scalar()
    if opclass is None:
        try:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) not in _EXTENSION_UNAVAILABLE:
                raise
            logger.info(ENABLE_HINT, extra={"reason": str(exc.orig)})
            return None
        opclass = connection.execute(find).scalar()
    return None if opclass is None else str(opclass)


def _build(connection: Connection, indexes: dict[str, bool], name: str, table: str, using: str) -> bool:
    """Build ``name`` concurrently unless a valid one exists; False if it could not be."""
    if indexes.get(name):
        return True
    try:
        if name in indexes:
            connection.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
        connection.execute(text(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {table} {using}"))
    except _RETRYABLE as exc:
        logger.warning(
            "Could not build search index %s; searches of %s scan until a later attempt builds it",
            name,
            table,
            extra={"reason": _reason(exc)},
        )
        return False
    return True
