"""The search vectors and indexes match what the queries read, and maintaining them never fails.

What PostgreSQL does with them (the trigger, the backfill, concurrent builds,
the planner using them, a long description) is held by
``tests/integration/reporting/services/report_store_postgres_test.py``.
"""

import importlib.util
import logging
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

from reporting.services.report_store import search_indexes
from reporting.services.report_store.resource_search import SOURCES
from reporting.services.report_store.search_indexes import (
    NAME_COLUMNS,
    SEARCH_COLUMNS,
    SEARCH_KEYS,
    ensure_search_indexes,
    maintain_search_indexes,
)
from reporting.services.report_store.sql import REPORT_SEARCH_CONFIG

_REVISION = Path(__file__).resolve().parents[5] / "reporting/migrations/versions/0022_resource_search_vectors.py"


def _revision() -> ModuleType:
    spec = importlib.util.spec_from_file_location("resource_search_vectors", _REVISION)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_source_has_a_vector_of_the_columns_it_searches():
    """A mismatch would leave a kind without a vector, or with one of other text (STO-020)."""
    searched = {source.table: (source.name_col, source.text_col) for source in SOURCES.values()}
    assert SEARCH_COLUMNS == searched
    assert _revision().TABLES == searched
    assert NAME_COLUMNS == {"reports": "name", **{source.table: source.name_col for source in SOURCES.values()}}


def test_the_backfill_walks_each_table_by_its_primary_key():
    keys = {
        source.table: tuple(column.name for column in source.model.__table__.primary_key.columns)  # type: ignore[attr-defined]
        for source in SOURCES.values()
    }
    assert SEARCH_KEYS == keys


def test_the_migration_and_the_queries_agree_on_configuration_and_bounds():
    revision = _revision()
    assert revision.CONFIG == search_indexes.SEARCH_CONFIG == REPORT_SEARCH_CONFIG
    assert (revision.NAME_CHARS, revision.TEXT_CHARS) == (search_indexes.NAME_CHARS, search_indexes.TEXT_CHARS)


async def test_nothing_is_maintained_off_postgres(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'indexes.db'}")
    try:
        assert await ensure_search_indexes(engine) is True
    finally:
        await engine.dispose()


def _refusal(sqlstate: str | None) -> Exception:
    orig = Exception("refused")
    orig.sqlstate = sqlstate  # type: ignore[attr-defined]
    return orig


def _connection(
    *,
    refuse: str = "",
    sqlstate: str | None = "42501",
    indexes: dict[str, bool] | None = None,
    locked: bool = False,
    opclass: str | None = None,
) -> MagicMock:
    """A PostgreSQL connection that refuses statements containing ``refuse`` with ``sqlstate``, and records the rest.

    Every table already has its vectors.
    """
    connection = MagicMock()
    connection.executed = []

    def execute(statement, params=None):
        sql = str(statement)
        connection.executed.append(sql)
        if refuse and refuse in sql:
            raise ProgrammingError(sql, params, _refusal(sqlstate))
        result = MagicMock()
        result.first.return_value = None
        result.scalar.return_value = 0
        if "pg_try_advisory_lock" in sql:
            result.scalar.return_value = not locked
        elif "pg_extension" in sql:
            result.scalar.return_value = opclass
        elif "pg_tables" in sql:
            result.__iter__.return_value = iter([(table,) for table in NAME_COLUMNS])
        elif "pg_index" in sql:
            result.__iter__.return_value = iter(list((indexes or {}).items()))
        return result

    connection.execute.side_effect = execute
    return connection


@pytest.mark.parametrize(
    "sqlstate",
    [
        "42501",  # permission denied
        "0A000",  # not available, since PostgreSQL 15
        "58P01",  # no control file, before 15
    ],
)
def test_a_refused_extension_logs_how_to_enable_it_and_still_builds_full_text(sqlstate, caplog):
    connection = _connection(refuse="CREATE EXTENSION", sqlstate=sqlstate)

    with caplog.at_level(logging.INFO, logger=search_indexes.__name__):
        # Nothing left that another attempt could do.
        assert search_indexes._ensure(connection) is True

    built = [sql for sql in connection.executed if sql.startswith("CREATE INDEX")]
    assert all("CONCURRENTLY" in sql for sql in built)
    assert len(built) == len(SEARCH_COLUMNS)
    assert all("USING gin (search_vector)" in sql for sql in built)
    assert search_indexes.ENABLE_HINT in caplog.text
    assert "pg_advisory_unlock" in connection.executed[-1]


@pytest.mark.parametrize("sqlstate", ["55P03", "40P01", None])
def test_a_transient_extension_failure_is_retried_not_taken_as_a_refusal(sqlstate, caplog):
    """A lock timeout or deadlock says nothing about whether pg_trgm can be installed."""
    connection = _connection(refuse="CREATE EXTENSION", sqlstate=sqlstate)

    with caplog.at_level(logging.INFO, logger=search_indexes.__name__):
        assert search_indexes._ensure(connection) is False

    assert search_indexes.ENABLE_HINT not in caplog.text
    assert "retried later" in caplog.text
    built = [sql for sql in connection.executed if sql.startswith("CREATE INDEX")]
    assert len(built) == len(SEARCH_COLUMNS)
    assert "pg_advisory_unlock" in connection.executed[-1]


def test_a_driver_failure_setting_up_the_extension_is_retried():
    connection = _connection()
    execute = connection.execute.side_effect

    def timing_out(statement, params=None):
        if "CREATE EXTENSION" in str(statement):
            raise TimeoutError
        return execute(statement, params)

    connection.execute.side_effect = timing_out

    assert search_indexes._ensure(connection) is False


def test_the_operator_class_is_quoted_once():
    """``regnamespace::text`` already quotes a mixed-case schema; quoting that again names another."""
    connection = _connection(opclass='"Extensions".gin_trgm_ops')

    search_indexes._ensure(connection)

    lookup = next(sql for sql in connection.executed if "pg_extension" in sql)
    assert "quote_ident(n.nspname)" in lookup and "regnamespace" not in lookup
    assert any('lower(name) "Extensions".gin_trgm_ops' in sql for sql in connection.executed)


def test_a_failed_build_is_logged_left_for_later_and_the_rest_continue(caplog):
    connection = _connection(refuse="ix_tools_search_vector ", opclass="public.gin_trgm_ops")

    with caplog.at_level(logging.WARNING, logger=search_indexes.__name__):
        assert search_indexes._ensure(connection) is False

    assert "ix_tools_search_vector" in caplog.text
    assert any("ix_plugins_search_vector " in sql for sql in connection.executed)


def test_a_valid_index_is_left_alone_and_an_invalid_one_rebuilt():
    connection = _connection(
        indexes={"ix_spaces_search_vector": True, "ix_tools_search_vector": False}, refuse="CREATE EXTENSION"
    )

    search_indexes._ensure(connection)

    assert not any("ix_spaces_search_vector " in sql for sql in connection.executed)
    assert "DROP INDEX CONCURRENTLY IF EXISTS ix_tools_search_vector" in connection.executed
    assert any(
        sql.startswith("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_tools_search_vector ") for sql in connection.executed
    )


def test_a_process_that_finds_another_working_goes_on_and_tries_later():
    """Waiting would deadlock with the other's concurrent build, which waits for this process's statement."""
    connection = _connection(locked=True)

    assert search_indexes._ensure(connection) is False

    assert not any("CREATE" in sql or "pg_advisory_unlock" in sql for sql in connection.executed)


@pytest.mark.parametrize(
    "error",
    [
        ProgrammingError("SELECT 1", {}, Exception("deadlock detected")),
        # How asyncpg's command timeout reaches SQLAlchemy.
        TimeoutError(),
        ConnectionResetError(),
    ],
)
async def test_a_database_or_driver_failure_is_left_for_a_later_attempt(error, caplog):
    engine = MagicMock()
    engine.dialect.name = "postgresql"
    engine.connect.side_effect = error

    with caplog.at_level(logging.WARNING, logger=search_indexes.__name__):
        assert await ensure_search_indexes(engine) is False

    assert "Could not finish the search indexes" in caplog.text


async def test_maintenance_tries_again_until_everything_is_in_place(mocker):
    attempts = mocker.patch.object(search_indexes, "ensure_search_indexes", AsyncMock(side_effect=[False, False, True]))
    sleep = mocker.patch.object(search_indexes.asyncio, "sleep", AsyncMock())

    await maintain_search_indexes(MagicMock(), retry_seconds=5)

    assert attempts.await_count == 3
    assert [call.args for call in sleep.await_args_list] == [(5,), (5,)]
