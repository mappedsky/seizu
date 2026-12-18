"""The search indexes' definitions agree with the queries, and the optional trigram step never fails startup.

What PostgreSQL does with them (the indexes exist, the planner uses them, a
non-default extension schema) is held by
``tests/integration/reporting/services/report_store_postgres_test.py``.
"""

import importlib.util
import logging
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

from reporting.services.report_store import search_indexes
from reporting.services.report_store.resource_search import SOURCES
from reporting.services.report_store.search_indexes import NAME_COLUMNS, ensure_name_trigram_indexes

_REVISION = Path(__file__).resolve().parents[5] / "reporting/migrations/versions/0022_resource_search.py"


def _revision() -> ModuleType:
    spec = importlib.util.spec_from_file_location("resource_search_revision", _REVISION)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_indexes_what_every_source_searches():
    """A mismatch would leave search reading a column built from different text (STO-020)."""
    searched = {source.model.__tablename__: (source.name_col, source.text_col) for source in SOURCES.values()}

    assert _revision().TABLES == searched


def test_every_suggested_table_has_a_trigram_index_on_its_name():
    named = {source.model.__tablename__: source.name_col for source in SOURCES.values()}

    assert NAME_COLUMNS == {"reports": "name", **named}


async def test_the_trigram_step_does_nothing_off_postgres(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'trgm.db'}")
    try:
        async with engine.begin() as connection:
            assert await connection.run_sync(ensure_name_trigram_indexes) is False
    finally:
        await engine.dispose()


def _postgres_connection(fail: str) -> MagicMock:
    """A connection on which statements containing ``fail`` are refused."""
    connection = MagicMock()
    connection.dialect.name = "postgresql"
    connection.begin_nested.side_effect = lambda: nullcontext()
    executed: list[str] = []

    def execute(statement, params=None):
        sql = str(statement)
        executed.append(sql)
        if fail in sql:
            raise ProgrammingError(sql, params, Exception("permission denied to create extension"))
        result = MagicMock()
        if "pg_extension" in sql:
            result.scalar.return_value = None
        elif "pg_tables" in sql:
            result.__iter__.return_value = iter([(table,) for table in NAME_COLUMNS])
        elif "pg_indexes" in sql:
            result.__iter__.return_value = iter([])
        return result

    connection.execute.side_effect = execute
    connection.executed = executed
    return connection


def test_a_refused_extension_logs_how_to_enable_it_and_creates_nothing(caplog):
    connection = _postgres_connection(fail="CREATE EXTENSION")

    with caplog.at_level(logging.INFO, logger=search_indexes.__name__):
        assert ensure_name_trigram_indexes(connection) is False

    assert connection.begin_nested.called
    assert not any("CREATE INDEX" in sql for sql in connection.executed)
    assert search_indexes.ENABLE_HINT in caplog.text
