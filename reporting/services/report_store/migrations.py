"""Programmatic Alembic runner for the report store and for workflow plugins' tables."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

# Taken by everything that changes the schema. The plugins' check compares the
# database's tables, so no other migration may change them meanwhile.
_LOCK = text("SELECT pg_advisory_xact_lock(hashtext('seizu-report-store-schema-migrations'))")
_TABLES = text(
    "SELECT c.relname, c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p')"
)


async def _lock(connection: AsyncConnection) -> None:
    """Wait for other processes' migrations, until the end of this transaction."""
    if connection.dialect.name == "postgresql":
        await connection.execute(_LOCK)


def _upgrade(connection: Connection, config: Config) -> None:
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


def _config(engine: AsyncEngine) -> Config:
    root = Path(__file__).resolve().parents[2]
    # The engine is the authoritative connection target. Reading settings
    # again breaks callers that supply an engine directly (including tests)
    # and risks migrating a different database than the one initialized.
    url = engine.url
    config = Config()
    config.set_main_option("script_location", str(root / "migrations"))
    config.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
    return config


async def run_schema_migrations(engine: AsyncEngine) -> None:
    config = _config(engine)
    async with engine.begin() as connection:
        # Gunicorn workers may start concurrently. Serialize the one-time
        # upgrade in PostgreSQL so two processes cannot race to add the
        # same column or stamp the Alembic version table.
        await _lock(connection)
        await connection.run_sync(_upgrade, config)


def _tables(connection: Connection) -> set[tuple[str, int | None]]:
    """The name of every table in the current schema, with an identity that a table recreated under it does not keep.

    Only PostgreSQL has the identity.
    """
    if connection.dialect.name == "postgresql":
        return {(row.relname, row.oid) for row in connection.execute(_TABLES)}
    return {(name, None) for name in inspect(connection).get_table_names()}


def _upgrade_plugin(connection: Connection, config: Config, prefix: str) -> None:
    before = _tables(connection)
    _upgrade(connection, config)
    changed = {name for name, _ in before ^ _tables(connection)}
    if foreign := sorted(name for name in changed if not name.startswith(prefix)):
        raise ValueError(f"its migrations create, drop or replace {foreign}; its tables must be named '{prefix}…'")


async def run_plugin_migrations(engine: AsyncEngine, versions: Path, prefix: str) -> None:
    """Upgrade one workflow plugin's tables to the head of the revisions in ``versions``.

    The revisions have a history of their own, in ``<prefix>alembic_version``. Raises
    ``ValueError``, and changes nothing, if they create, drop or replace a table whose
    name does not start with ``prefix``. Other changes to such a table, and tables in
    another schema than the current one, are not noticed.
    """
    config = _config(engine)
    # "os" splits on ":" only. The default also splits on spaces and commas.
    config.set_main_option("path_separator", "os")
    config.set_main_option("version_locations", str(versions).replace("%", "%%"))
    config.attributes["version_table"] = f"{prefix}alembic_version"
    async with engine.begin() as connection:
        await _lock(connection)
        await connection.run_sync(_upgrade_plugin, config, prefix)
