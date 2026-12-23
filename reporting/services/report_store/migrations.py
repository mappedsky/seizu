"""Programmatic Alembic runner for the report store and for workflow plugins' tables."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine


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
        if connection.dialect.name == "postgresql":
            # Gunicorn workers may start concurrently. Serialize the one-time
            # upgrade in PostgreSQL so two processes cannot race to add the
            # same column or stamp the Alembic version table.
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('seizu-report-store-schema-migrations'))")
            )
        await connection.run_sync(_upgrade, config)


def _upgrade_plugin(connection: Connection, config: Config, prefix: str) -> None:
    before = set(inspect(connection).get_table_names())
    _upgrade(connection, config)
    changed = before ^ set(inspect(connection).get_table_names())
    if foreign := sorted(name for name in changed if not name.startswith(prefix)):
        raise ValueError(f"its migrations create or drop {foreign}; its tables must be named '{prefix}…'")


async def run_plugin_migrations(engine: AsyncEngine, versions: Path, prefix: str) -> None:
    """Upgrade one workflow plugin's tables to the head of the revisions in ``versions``.

    The revisions have a history of their own, in ``<prefix>alembic_version``. Raises
    ``ValueError``, and changes nothing, if they create or drop a table whose name
    does not start with ``prefix``.
    """
    config = _config(engine)
    # "os" splits on ":" only. The default also splits on spaces and commas.
    config.set_main_option("path_separator", "os")
    config.set_main_option("version_locations", str(versions).replace("%", "%%"))
    config.attributes["version_table"] = f"{prefix}alembic_version"
    async with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            # One lock for every plugin: the check above compares the database's
            # tables, so another plugin's must not appear meanwhile.
            await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('seizu-workflow-plugin-migrations'))"))
        await connection.run_sync(_upgrade_plugin, config, prefix)
