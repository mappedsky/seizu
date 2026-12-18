"""Optional trigram indexes behind autocomplete, created at startup when PostgreSQL allows.

Autocomplete matches any part of a name (``LIKE '%text%'``), which only a
``pg_trgm`` index serves. The extension ships with PostgreSQL but not every
deployment may install it, so it is optional: each startup tries to install
it, and once it is there creates any missing index. Without it, suggestions
still work by scanning names. This runs outside Alembic, whose revisions run
once, so an extension installed later still gets its indexes (STO-021).

Imports nothing from the store, so the migration runner can use it.
"""

import logging

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

logger = logging.getLogger(__name__)

#: Table -> the name column autocomplete matches. Must cover the tables in
#: ``resource_search.SOURCES`` and ``reports``; a test holds them.
NAME_COLUMNS: dict[str, str] = {
    "reports": "name",
    "spaces": "name",
    "subspaces": "name",
    "scheduled_queries": "name",
    "toolsets": "name",
    "tools": "name",
    "plugins": "name",
    "plugin_skills": "title",
    "scheduled_chats": "name",
}

ENABLE_HINT = (
    "Autocomplete scans names instead of using an index: the pg_trgm extension is not installed and "
    "Seizu's database user may not install it. Run CREATE EXTENSION pg_trgm; in Seizu's database "
    "(or grant that user CREATE on it) and restart Seizu to add the indexes."
)


def trigram_index(table: str) -> str:
    return f"ix_{table}_name_trgm"


def _extension_schema(connection: Connection) -> str | None:
    return connection.execute(
        text("SELECT extnamespace::regnamespace::text FROM pg_extension WHERE extname = 'pg_trgm'")
    ).scalar()


def ensure_name_trigram_indexes(connection: Connection) -> bool:
    """Install ``pg_trgm`` if possible and create any missing name index; True when they all exist.

    Never raises for a database that refuses: every statement runs in a
    savepoint, so a refusal leaves the caller's transaction usable.
    """
    if connection.dialect.name != "postgresql":
        return False
    schema = _extension_schema(connection)
    if schema is None:
        try:
            with connection.begin_nested():
                connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        except DBAPIError as exc:
            logger.info(ENABLE_HINT, extra={"reason": str(exc.orig)})
            return False
        schema = _extension_schema(connection)
        if schema is None:
            return False
    existing = {
        row[0]
        for row in connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"))
    }
    # Checked first because CREATE INDEX IF NOT EXISTS still locks the table
    # against writes before it notices the index is there.
    indexed = {
        row[0]
        for row in connection.execute(text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()"))
    }
    # The operator class lives in the extension's schema, which need not be on
    # the search path; quote_ident() renders it safely.
    opclass = connection.execute(text("SELECT quote_ident(:schema) || '.gin_trgm_ops'"), {"schema": schema}).scalar()
    complete = True
    for table, column in NAME_COLUMNS.items():
        if table not in existing:
            complete = False
            continue
        if trigram_index(table) in indexed:
            continue
        try:
            with connection.begin_nested():
                connection.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS {trigram_index(table)} "
                        f"ON {table} USING gin (lower({column}) {opclass})"
                    )
                )
        except DBAPIError as exc:
            logger.warning(
                "Could not create the autocomplete index on %s; suggestions there scan names",
                table,
                extra={"reason": str(exc.orig)},
            )
            complete = False
    return complete
