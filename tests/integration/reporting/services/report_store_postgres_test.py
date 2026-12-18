"""PostgreSQL contracts that SQLite cannot represent (STO-004, STO-005)."""

import asyncio
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from sqlalchemy import event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from reporting import settings
from reporting.schema.chat import ChatTurnCommand
from reporting.services.report_store import resource_search
from reporting.services.report_store import sql as sql_module
from reporting.services.report_store.migrations import run_schema_migrations
from reporting.services.report_store.search_indexes import NAME_COLUMNS, trigram_index
from reporting.services.report_store.sql import SQLModelReportStore


def _postgres_url():
    configured = os.environ.get("TEST_POSTGRES_URL")
    if not configured:
        pytest.skip("TEST_POSTGRES_URL is required for PostgreSQL contract tests")
    return make_url(configured).set(drivername="postgresql+asyncpg")


@asynccontextmanager
async def _isolated_engine() -> AsyncIterator[AsyncEngine]:
    url = _postgres_url()
    schema = f"test_{uuid4().hex}"
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        yield engine
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


async def test_migrations_are_fresh_idempotent_and_create_postgres_indexes() -> None:
    async with _isolated_engine() as engine:
        await run_schema_migrations(engine)
        await run_schema_migrations(engine)

        async with engine.connect() as connection:
            tables, indexes = await connection.run_sync(
                lambda sync: (
                    set(inspect(sync).get_table_names()),
                    {index["name"] for index in inspect(sync).get_indexes("chat_turns")},
                )
            )

        assert {"reports", "chat_turns", "plugin_blobs", "model_profiles"} <= tables
        assert "uq_chat_turns_one_running" in indexes


async def test_postgres_serializes_concurrent_turn_admission(mocker) -> None:
    async with _isolated_engine() as engine:
        await run_schema_migrations(engine)
        mocker.patch.object(sql_module, "_get_engine", return_value=engine, autospec=True)
        store = SQLModelReportStore()
        chat = await store.create_chat_session("user-1", "Contract")
        command = ChatTurnCommand(
            message="hello", permission_cap=[], timeout_seconds=settings.CHAT_TURN_TIMEOUT_SECONDS
        )

        first, second = await asyncio.gather(
            store.admit_chat_turn("user-1", chat.thread_id, "message-1", "text-1", "contract-key-1", command),
            store.admit_chat_turn("user-1", chat.thread_id, "message-2", "text-2", "contract-key-2", command),
        )

        assert {first.outcome, second.outcome} == {"created", "busy"}


async def test_postgres_resolves_concurrent_idempotent_admission(mocker) -> None:
    async with _isolated_engine() as engine:
        await run_schema_migrations(engine)
        mocker.patch.object(sql_module, "_get_engine", return_value=engine, autospec=True)
        store = SQLModelReportStore()
        chat = await store.create_chat_session("user-1", "Contract")
        command = ChatTurnCommand(
            message="hello", permission_cap=[], timeout_seconds=settings.CHAT_TURN_TIMEOUT_SECONDS
        )

        first, second = await asyncio.gather(
            store.admit_chat_turn("user-1", chat.thread_id, "message-1", "text-1", "contract-key-3", command),
            store.admit_chat_turn("user-1", chat.thread_id, "message-1", "text-1", "contract-key-3", command),
        )

        assert {first.outcome, second.outcome} == {"created", "existing"}
        assert first.turn is not None and second.turn is not None
        assert first.turn.turn_id == second.turn.turn_id


async def _search_statements(engine: AsyncEngine) -> list[tuple[str, tuple]]:
    """The SQL that search and suggestions send, one statement per kind, with its parameters."""
    captured: list[tuple[str, tuple]] = []

    def grab(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        if "search_vector" in statement or "LIKE" in statement:
            captured.append((statement, tuple(parameters)))

    event.listen(engine.sync_engine, "before_cursor_execute", grab)
    try:
        async with AsyncSession(engine) as session:
            await resource_search.search_resources(
                session, "github security", "user-1", list(resource_search.SOURCES), 5, postgres=True
            )
        async with AsyncSession(engine) as session:
            await resource_search.suggest(session, "github sec", "user-1", ["report", *resource_search.SOURCES], 8)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", grab)
    return captured


async def test_search_and_suggestions_can_use_their_indexes() -> None:
    """Every searched table has both indexes, and each query can be served by them (STO-020, STO-021).

    The extension lives outside the test's schema, which is all that is on its
    search path, so this also holds the schema-qualified operator class.
    """
    async with _isolated_engine() as engine:
        await run_schema_migrations(engine)
        await run_schema_migrations(engine)

        async with engine.connect() as connection:
            indexes = await connection.run_sync(
                lambda sync: {
                    table: {index["name"] for index in inspect(sync).get_indexes(table)} for table in NAME_COLUMNS
                }
            )
        for table in NAME_COLUMNS:
            assert trigram_index(table) in indexes[table]
        for source in resource_search.SOURCES.values():
            table = source.model.__tablename__
            assert f"ix_{table}_search_vector" in indexes[table]

        owners = {
            source.model.__tablename__: source.owner_col
            for source in resource_search.SOURCES.values()
            if source.owner_col
        }
        statements = await _search_statements(engine)
        assert len(statements) == len(resource_search.SOURCES) * 2 + 1
        async with engine.connect() as connection:
            raw = (await connection.get_raw_connection()).driver_connection
            # Small tables are cheaper to scan, so rule out every other path
            # and see whether the planner can reach the index at all.
            await raw.execute("SET enable_seqscan = off; SET enable_indexscan = off")
            for statement, parameters in statements:
                match = re.search(r"\bFROM\s+(\w+)", statement)
                assert match, statement
                table = match.group(1)
                plan = "\n".join(row[0] for row in await raw.fetch(f"EXPLAIN {statement}", *parameters))
                allowed = {f"ix_{table}_search_vector" if "search_vector" in statement else trigram_index(table)}
                # A table searched only for the caller's own rows may start
                # from those instead, which is narrower still.
                owner = owners.get(table)
                if owner:
                    allowed.add(f"ix_{table}_{owner}")
                assert any(f"Bitmap Index Scan on {index}" in plan for index in allowed), plan
