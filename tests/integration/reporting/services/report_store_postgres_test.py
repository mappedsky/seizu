"""PostgreSQL contracts that SQLite cannot represent (STO-004, STO-005)."""

import asyncio
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from sqlalchemy import event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from reporting import settings
from reporting.schema.chat import ChatTurnCommand
from reporting.services.report_store import resource_search, search_indexes
from reporting.services.report_store import sql as sql_module
from reporting.services.report_store.migrations import _lock, run_plugin_migrations, run_schema_migrations
from reporting.services.report_store.search_indexes import (
    NAME_COLUMNS,
    SEARCH_COLUMNS,
    ensure_search_indexes,
    search_index,
    trigram_index,
)
from reporting.services.report_store.sql import PluginRecord, PluginSkillRecord, SQLModelReportStore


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
    """The SQL search and suggestions send, with its parameters: one statement per searched kind, then one."""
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


async def _indexes(engine: AsyncEngine) -> dict[str, bool]:
    """Each index in the engine's schema, and whether it is valid."""
    async with engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT c.relname, i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = current_schema()"
            )
        )
        return {name: valid for name, valid in rows}


async def test_search_and_suggestions_can_use_their_indexes() -> None:
    """Every searched table has both indexes, valid, and each query can be served by them (STO-020, STO-021).

    The extension lives outside the test's schema, which is all that is on its
    search path, so this also holds the schema-qualified operator class.
    """
    async with _isolated_engine() as engine:
        await run_schema_migrations(engine)
        await run_schema_migrations(engine)
        assert await ensure_search_indexes(engine) is True

        indexes = await _indexes(engine)
        for table in NAME_COLUMNS:
            assert indexes.get(trigram_index(table)) is True, table
        for table in SEARCH_COLUMNS:
            assert indexes.get(search_index(table)) is True, table

        owners = {source.table: source.owner_col for source in resource_search.SOURCES.values() if source.owner_col}
        statements = await _search_statements(engine)
        assert len(statements) == len(resource_search.SOURCES) + 1
        async with engine.connect() as connection:
            raw = (await connection.get_raw_connection()).driver_connection
            # Small tables are cheaper to scan, so rule out every other path
            # and see whether the planner can reach the index at all.
            await raw.execute("SET enable_seqscan = off; SET enable_indexscan = off")
            *searches, (suggestion, suggestion_parameters) = statements
            for statement, parameters in searches:
                match = re.search(r"\bFROM\s+(\w+)", statement)
                assert match, statement
                table = match.group(1)
                plan = "\n".join(row[0] for row in await raw.fetch(f"EXPLAIN {statement}", *parameters))
                _assert_indexed(plan, table, search_index(table), owners)
            plan = "\n".join(row[0] for row in await raw.fetch(f"EXPLAIN {suggestion}", *suggestion_parameters))
            for table in NAME_COLUMNS:
                _assert_indexed(plan, table, trigram_index(table), owners)


def _assert_indexed(plan: str, table: str, index: str, owners: dict[str, str]) -> None:
    allowed = {index}
    # A table searched only for the caller's own rows may start from those
    # instead, which is narrower still.
    if table in owners:
        allowed.add(f"ix_{table}_{owners[table]}")
    assert any(f"Bitmap Index Scan on {name}" in plan for name in allowed), plan


async def test_processes_starting_together_all_start(caplog) -> None:
    """Gunicorn starts several workers at once; building the indexes must not deadlock them (STO-021).

    A failure would not stop startup, so the log is what shows one.
    """

    async def start() -> None:
        await run_schema_migrations(engine)
        await ensure_search_indexes(engine)

    async with _isolated_engine() as engine:
        with caplog.at_level(logging.WARNING, logger="reporting.services.report_store.search_indexes"):
            await asyncio.gather(*(start() for _ in range(4)))
        assert not caplog.records, caplog.text
        # Whoever did not get the lock leaves the rest to its next attempt.
        assert await ensure_search_indexes(engine) is True

        indexes = await _indexes(engine)
        assert all(indexes.get(search_index(table)) for table in SEARCH_COLUMNS)


async def test_a_long_description_blocks_neither_the_index_nor_a_write(mocker) -> None:
    """PostgreSQL refuses a tsvector over 1 MB; the stored vector is bounded, the stored text is not."""
    words = [f"w{i:06x}" for i in range(300_000)]
    description = " ".join(words)
    async with _isolated_engine() as engine:
        await run_schema_migrations(engine)
        mocker.patch.object(sql_module, "_get_engine", return_value=engine, autospec=True)
        store = SQLModelReportStore()
        await store.create_toolset(
            toolset_id="before", name="Long before", description=description, enabled=True, created_by="u1"
        )
        async with engine.begin() as connection:
            with pytest.raises(DBAPIError, match="too long for tsvector"):
                async with connection.begin_nested():
                    await connection.execute(text("SELECT to_tsvector('english', description) FROM toolsets"))
            # As a row written before the trigger existed.
            await connection.execute(text("UPDATE toolsets SET search_vector = NULL"))

        assert await ensure_search_indexes(engine) is True
        await store.create_toolset(
            toolset_id="after", name="Long after", description=description, enabled=True, created_by="u1"
        )
        async with AsyncSession(engine) as session:
            early = await resource_search.search_resources(session, words[1], "u1", ["toolset"], 5, postgres=True)
        async with AsyncSession(engine) as session:
            late = await resource_search.search_resources(session, words[-1], "u1", ["toolset"], 5, postgres=True)
        assert {r.id for r in early} == {"before", "after"}
        # Past the bound, a description is stored but not searched.
        assert late == []
        stored = await store.get_toolset("after")
        assert stored is not None and stored.description == description


async def test_a_row_in_use_delays_only_itself(mocker) -> None:
    """The backfill skips a locked row, fills the rest, builds the index, and fills that row next time."""
    now = "2026-01-01T00:00:00+00:00"
    async with _isolated_engine() as engine:
        await run_schema_migrations(engine)
        async with AsyncSession(engine) as session:
            session.add_all(
                [
                    PluginRecord(plugin_id=f"p{n}", name=f"Ledger {n}", created_at=now, updated_at=now, created_by="u1")
                    for n in range(5)
                ]
            )
            await session.commit()
        async with engine.begin() as connection:
            await connection.execute(text("UPDATE plugins SET search_vector = NULL"))
        mocker.patch.object(search_indexes, "BACKFILL_BATCH", 2)

        # Only around the backfill: a concurrent index build waits for every
        # older transaction, whatever it locks.
        async with engine.connect() as holder, engine.connect() as worker:
            transaction = await holder.begin()
            await holder.execute(text("SELECT 1 FROM plugins WHERE plugin_id = 'p1' FOR UPDATE"))
            autocommit = await worker.execution_options(isolation_level="AUTOCOMMIT")
            await autocommit.execute(text("SET lock_timeout = '30s'"))
            # Skipped, not waited for until the lock timeout.
            filled = await asyncio.wait_for(autocommit.run_sync(search_indexes._backfill, "plugins"), 10)
            await transaction.rollback()
        assert filled is False

        async with engine.connect() as connection:
            empty = await connection.scalar(
                text("SELECT array_agg(plugin_id) FROM plugins WHERE search_vector IS NULL")
            )
        assert empty == ["p1"]

        assert await ensure_search_indexes(engine) is True
        async with AsyncSession(engine) as session:
            found = await resource_search.search_resources(session, "ledger", "u1", ["plugin"], 10, postgres=True)
        assert sorted(r.id for r in found) == [f"p{n}" for n in range(5)]


async def test_the_trigger_keeps_vectors_current_and_the_backfill_fills_old_rows(mocker) -> None:
    """Rows from before the trigger are filled in batches, walked by a two-column key here (STO-021)."""
    now = "2026-01-01T00:00:00+00:00"
    async with _isolated_engine() as engine:
        await run_schema_migrations(engine)
        async with AsyncSession(engine) as session:
            session.add_all(
                [PluginRecord(plugin_id=p, name=p, created_at=now, updated_at=now, created_by="u1") for p in "ab"]
                + [
                    PluginSkillRecord(
                        plugin_id=plugin,
                        skill_id=f"s{n}",
                        portable_name=f"s{n}",
                        title=f"Ledger skill {plugin}{n}",
                        template="",
                        source_path="",
                        revision=1,
                        package_digest="",
                    )
                    for plugin in "ab"
                    for n in range(3)
                ]
            )
            await session.commit()
        async with engine.begin() as connection:
            filled = (
                await connection.execute(text("SELECT count(*) FROM plugin_skills WHERE search_vector IS NOT NULL"))
            ).scalar()
            assert filled == 6  # by the trigger, on insert
            await connection.execute(text("UPDATE plugin_skills SET search_vector = NULL"))
            # An update of the title refreshes the vector.
            await connection.execute(text("UPDATE plugins SET name = 'renamed', description = 'Quarterly ledger'"))

        mocker.patch.object(search_indexes, "BACKFILL_BATCH", 2)
        assert await ensure_search_indexes(engine) is True

        async with engine.connect() as connection:
            empty = (
                await connection.execute(text("SELECT count(*) FROM plugin_skills WHERE search_vector IS NULL"))
            ).scalar()
        assert empty == 0
        async with AsyncSession(engine) as session:
            skills = await resource_search.search_resources(
                session, "ledger", "u1", ["skill", "plugin"], 10, postgres=True
            )
        assert sorted((r.kind, r.id) for r in skills) == [("plugin", "a"), ("plugin", "b")] + [
            ("skill", f"s{n}") for n in (0, 0, 1, 1, 2, 2)
        ]


async def test_a_plugins_refused_migrations_change_nothing(tmp_path) -> None:
    (tmp_path / "0001_step.py").write_text(
        "import sqlalchemy as sa\nfrom alembic import op\nrevision = '0001'\ndown_revision = None\n"
        "def upgrade():\n"
        "    op.create_table('plugin_one__a', sa.Column('id', sa.Integer))\n"
        "    op.create_table('elsewhere', sa.Column('id', sa.Integer))\n"
    )
    async with _isolated_engine() as engine:
        with pytest.raises(ValueError, match="elsewhere"):
            await run_plugin_migrations(engine, tmp_path, "plugin_one__")
        async with engine.connect() as connection:
            assert await connection.run_sync(lambda sync: inspect(sync).get_table_names()) == []

        (tmp_path / "0001_step.py").write_text(
            (tmp_path / "0001_step.py").read_text().replace("elsewhere", "plugin_one__b")
        )
        # Two workers starting at once.
        await asyncio.gather(*(run_plugin_migrations(engine, tmp_path, "plugin_one__") for _ in range(2)))
        async with engine.connect() as connection:
            tables = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
        assert set(tables) == {"plugin_one__a", "plugin_one__b", "plugin_one__alembic_version"}


async def test_a_plugin_cannot_replace_a_table_under_its_name(tmp_path) -> None:
    (tmp_path / "0001_step.py").write_text(
        "import sqlalchemy as sa\nfrom alembic import op\nrevision = '0001'\ndown_revision = None\n"
        "def upgrade():\n"
        "    op.drop_table('elsewhere')\n"
        "    op.create_table('elsewhere', sa.Column('id', sa.Integer))\n"
    )
    async with _isolated_engine() as engine:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE elsewhere (id integer)"))
            await connection.execute(text("INSERT INTO elsewhere VALUES (1)"))
        with pytest.raises(ValueError, match="replace .'elsewhere'"):
            await run_plugin_migrations(engine, tmp_path, "plugin_one__")
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT id FROM elsewhere")) == 1


async def test_plugin_migrations_wait_for_seizus_own(tmp_path) -> None:
    (tmp_path / "0001_step.py").write_text(
        "import sqlalchemy as sa\nfrom alembic import op\nrevision = '0001'\ndown_revision = None\n"
        "def upgrade():\n"
        "    op.create_table('plugin_one__a', sa.Column('id', sa.Integer))\n"
    )
    # Another session, waiting for a lock that this one holds.
    waiting = text(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        " AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
    )
    async with _isolated_engine() as engine:
        async with engine.begin() as connection:
            await _lock(connection)
            migration = asyncio.create_task(run_plugin_migrations(engine, tmp_path, "plugin_one__"))
            await connection.execute(text("CREATE TABLE core_table (id integer)"))
            async with asyncio.timeout(10):
                while not await connection.scalar(waiting):
                    assert not migration.done()
                    await asyncio.sleep(0.05)
        await asyncio.wait_for(migration, 10)
