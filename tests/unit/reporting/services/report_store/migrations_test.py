"""Tests for the Alembic schema migrations run at SQL report-store startup.

The riskiest case is a *fresh* database: the baseline revision calls
``SQLModel.metadata.create_all``, so every later revision runs against a schema
that already has the tables and columns it wants to add. Unguarded DDL there
fails on every new install.
"""

import json

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel

from reporting.services.report_store.migrations import run_schema_migrations


async def _inspect(engine, fn):
    async with engine.connect() as conn:
        return await conn.run_sync(lambda sync_conn: fn(sa.inspect(sync_conn)))


async def test_migrations_run_on_a_fresh_database(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    try:
        await run_schema_migrations(engine)

        tables = await _inspect(engine, lambda i: set(i.get_table_names()))
        assert {
            "spaces",
            "subspaces",
            "reports",
            "external_mcp_connections",
            "chat_elicitations",
            "delegated_tokens",
            "oauth_clients",
            "external_mcp_tool_listings",
            "remediation_forks",
            "remediation_pull_requests",
            "remediation_events",
            "graph_sync_outbox",
            "graph_sync_datasets",
            "report_search_chunks",
        } <= tables

        report_columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("reports")})
        assert {"space_id", "subspace_id"} <= report_columns
    finally:
        await engine.dispose()


async def test_chat_elicitations_upgrade_from_previous_revision(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'chat-input-upgrade.db'}")
    try:
        await run_schema_migrations(engine)
        async with engine.begin() as connection:
            await connection.execute(sa.text("DROP TABLE chat_elicitations"))
            await connection.execute(
                sa.text("UPDATE alembic_version SET version_num = '0013_external_mcp_elicitation'")
            )
        await run_schema_migrations(engine)
        columns = await _inspect(
            engine, lambda inspector: {c["name"] for c in inspector.get_columns("chat_elicitations")}
        )
        assert {"elicitation_id", "group_id", "user_id", "arguments_hash", "response_json"} <= columns
    finally:
        await engine.dispose()


async def test_query_history_prompt_upgrades_previous_revision(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'history-prompt-upgrade.db'}")
    try:
        await run_schema_migrations(engine)
        async with engine.begin() as connection:
            await connection.execute(sa.text("ALTER TABLE query_history DROP COLUMN prompt"))
            await connection.execute(
                sa.text(
                    "INSERT INTO query_history (history_id, user_id, query, executed_at) "
                    "VALUES ('h1', 'u1', 'RETURN 1', '2026-01-01T00:00:00+00:00')"
                )
            )
            await connection.execute(sa.text("UPDATE alembic_version SET version_num = '0015_subspace_position'"))
        await run_schema_migrations(engine)

        columns = await _inspect(engine, lambda i: [c["name"] for c in i.get_columns("query_history")])
        assert columns.count("prompt") == 1
        async with engine.connect() as connection:
            row = (await connection.execute(sa.text("SELECT prompt FROM query_history"))).one()
        assert row.prompt is None
    finally:
        await engine.dispose()


async def test_query_history_threads_gives_each_existing_entry_its_own(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'history-threads-upgrade.db'}")
    try:
        await run_schema_migrations(engine)
        async with engine.begin() as connection:
            await connection.execute(sa.text("DROP TABLE query_history_threads"))
            await connection.execute(sa.text("DROP INDEX ix_query_history_user_thread"))
            await connection.execute(sa.text("ALTER TABLE query_history DROP COLUMN thread_id"))
            await connection.execute(
                sa.text(
                    "INSERT INTO query_history (history_id, user_id, query, executed_at, prompt) VALUES "
                    "('h1', 'u1', 'RETURN 1', '2026-01-01T00:00:00+00:00', NULL), "
                    "('h2', 'u1', 'RETURN 2', '2026-01-02T00:00:00+00:00', 'two')"
                )
            )
            await connection.execute(
                sa.text("UPDATE alembic_version SET version_num = '0024_external_mcp_tool_listings'")
            )
        await run_schema_migrations(engine)

        async with engine.connect() as connection:
            entries = await connection.execute(sa.text("SELECT history_id, thread_id FROM query_history ORDER BY id"))
            assert [tuple(row) for row in entries] == [("h1", "h1"), ("h2", "h2")]
            threads = await connection.execute(
                sa.text("SELECT thread_id, title, updated_at FROM query_history_threads ORDER BY thread_id")
            )
            assert [tuple(row) for row in threads] == [
                ("h1", "RETURN 1", "2026-01-01T00:00:00+00:00"),
                ("h2", "two", "2026-01-02T00:00:00+00:00"),
            ]
        indexes = await _inspect(engine, lambda i: {x["name"] for x in i.get_indexes("query_history")})
        assert "ix_query_history_user_thread" in indexes
        await run_schema_migrations(engine)
    finally:
        await engine.dispose()


async def test_migrations_are_idempotent(tmp_path):
    """Re-running against an already-migrated database is a no-op."""
    db = tmp_path / "twice.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
    try:
        await run_schema_migrations(engine)
        await run_schema_migrations(engine)

        report_columns = await _inspect(engine, lambda i: [c["name"] for c in i.get_columns("reports")])
        assert report_columns.count("space_id") == 1
    finally:
        await engine.dispose()


async def test_connection_migration_upgrades_previous_head(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'connections-upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0011_model_profile_reasoning')"))
        await run_schema_migrations(engine)
        columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("external_mcp_connections")})
        assert columns == {
            "user_id",
            "proxy_name",
            "fingerprint",
            "status",
            "observed_at",
            "error_code",
            "elicitations_json",
        }
        await run_schema_migrations(engine)
    finally:
        await engine.dispose()


async def test_elicitation_migration_preserves_existing_connection(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'elicitation-upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0012_external_mcp_connections')"))
            await conn.execute(
                sa.text(
                    "CREATE TABLE external_mcp_connections (user_id VARCHAR, proxy_name VARCHAR, fingerprint VARCHAR, "
                    "status VARCHAR, observed_at VARCHAR, error_code VARCHAR)"
                )
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO external_mcp_connections "
                    "VALUES ('owner', 'gateway', 'config', 'connected', 'now', NULL)"
                )
            )
        await run_schema_migrations(engine)
        await run_schema_migrations(engine)
        async with engine.connect() as conn:
            row = (await conn.execute(sa.text("SELECT status, elicitations_json FROM external_mcp_connections"))).one()
            assert row == ("connected", None)
    finally:
        await engine.dispose()


async def test_spaces_migration_adds_columns_to_a_pre_existing_reports_table(tmp_path):
    """The upgrade path: an older database that predates the space columns.

    Because ``reports`` already exists, the baseline's ``create_all`` leaves it
    alone, so 0005 has to add the three columns explicitly.
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(
                sa.text(
                    "CREATE TABLE reports ("
                    "report_id VARCHAR PRIMARY KEY, name VARCHAR, current_version INTEGER,"
                    " created_at VARCHAR, updated_at VARCHAR, created_by VARCHAR,"
                    " updated_by VARCHAR, access JSON, pinned BOOLEAN)"
                )
            )
            await conn.execute(
                sa.text("INSERT INTO reports VALUES ('r1', 'Existing', 1, 'now', 'now', 'u1', 'u1', '{}', 0)")
            )

        await run_schema_migrations(engine)

        tables = await _inspect(engine, lambda i: set(i.get_table_names()))
        assert {"spaces", "subspaces"} <= tables
        report_columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("reports")})
        assert {"space_id", "subspace_id"} <= report_columns

        # The pre-existing row survives and defaults to "not in a space".
        async with engine.connect() as conn:
            row = (await conn.execute(sa.text("SELECT space_id, subspace_id FROM reports"))).one()
        assert row.space_id is None
        assert row.subspace_id is None
    finally:
        await engine.dispose()


async def test_retirement_migration_adds_the_column_and_index_to_an_existing_table(tmp_path):
    """The upgrade path for 0006: ``chat_sessions`` already exists, so the
    baseline's ``create_all`` leaves it alone and the revision has to add both
    the claim column and the index the reaper's sweep depends on."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'chat-upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(
                sa.text(
                    "CREATE TABLE chat_sessions ("
                    "id INTEGER PRIMARY KEY, user_id VARCHAR, thread_id VARCHAR, title VARCHAR,"
                    " created_at VARCHAR, updated_at VARCHAR, origin VARCHAR,"
                    " scheduled_chat_id VARCHAR, run_status VARCHAR, run_errors JSON)"
                )
            )
            await conn.execute(
                sa.text(
                    "INSERT INTO chat_sessions VALUES "
                    "(1, 'u1', 't1', 'Old', 'then', 'then', 'interactive', NULL, NULL, '[]')"
                )
            )

        await run_schema_migrations(engine)

        columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("chat_sessions")})
        assert "retiring_at" in columns
        indexes = await _inspect(engine, lambda i: {x["name"] for x in i.get_indexes("chat_sessions")})
        assert "ix_chat_sessions_origin_updated_at" in indexes

        # The pre-existing session survives, unclaimed.
        async with engine.connect() as conn:
            row = (await conn.execute(sa.text("SELECT thread_id, retiring_at FROM chat_sessions"))).one()
        assert (row.thread_id, row.retiring_at) == ("t1", None)
    finally:
        await engine.dispose()


async def test_a_fresh_database_gets_the_reaper_index_from_the_model(tmp_path):
    """0006 returns early on a fresh database, so the index has to come from the
    model's table args -- otherwise new installs sweep without one."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh-chat.db'}")
    try:
        await run_schema_migrations(engine)

        indexes = await _inspect(engine, lambda i: {x["name"] for x in i.get_indexes("chat_sessions")})
        assert "ix_chat_sessions_origin_updated_at" in indexes
    finally:
        await engine.dispose()


async def test_chat_turn_migration_creates_the_current_schema_after_0006(tmp_path):
    """The upgrade path from master must not rely on baseline ``create_all``.

    Chat-turn migrations developed on this branch were squashed before merge,
    so 0007 has to create the final schema directly rather than relying on an
    intermediate request-hash or client-token shape.
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'chat-turn-upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0006_chat_session_retirement')"))

        await run_schema_migrations(engine)

        tables = await _inspect(engine, lambda i: set(i.get_table_names()))
        assert {"chat_turns", "chat_turn_events"} <= tables

        turn_columns = await _inspect(engine, lambda i: {c["name"]: c for c in i.get_columns("chat_turns")})
        assert {"idempotency_key", "command"} <= turn_columns.keys()
        assert turn_columns["idempotency_key"]["nullable"] is False
        assert turn_columns["command"]["nullable"] is False
        assert "request_hash" not in turn_columns
        assert "client_token" not in turn_columns

        indexes = await _inspect(engine, lambda i: {x["name"] for x in i.get_indexes("chat_turns")})
        assert {
            "ix_chat_turns_thread_status",
            "ix_chat_turns_expires_at",
            "uq_chat_turns_one_running",
            "uq_chat_turns_idempotency_key",
        } <= indexes
    finally:
        await engine.dispose()


async def test_reasoning_migration_adds_session_selection_without_rewriting_profiles(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reasoning-upgrade.db'}")
    old_config = {
        "primary": {"model_id": "anthropic/primary", "reasoning_effort": "high"},
        "economy": {"model_id": "anthropic/economy", "reasoning_effort": "low"},
        "stage_overrides": {"worker": {"primary": {"model_id": None, "reasoning_effort": "medium"}}},
        "run_cost_budget_usd": 2,
    }
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0010_model_profiles')"))
            await conn.execute(sa.text("CREATE TABLE chat_sessions (id INTEGER PRIMARY KEY, model_profile_id VARCHAR)"))
            await conn.execute(
                sa.text("CREATE TABLE model_profiles (profile_id VARCHAR PRIMARY KEY, config JSON NOT NULL)")
            )
            await conn.execute(
                sa.text(
                    "CREATE TABLE model_profile_versions ("
                    "id INTEGER PRIMARY KEY, profile_id VARCHAR, version INTEGER, config JSON NOT NULL)"
                )
            )
            await conn.execute(
                sa.text("INSERT INTO model_profiles VALUES ('anthropic', :config)"),
                {"config": json.dumps(old_config)},
            )
            await conn.execute(
                sa.text("INSERT INTO model_profile_versions VALUES (1, 'anthropic', 1, :config)"),
                {"config": json.dumps(old_config)},
            )

        await run_schema_migrations(engine)

        columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("chat_sessions")})
        assert {"model_reasoning_effort", "model_profile_locked"} <= columns
        async with engine.connect() as conn:
            current = json.loads((await conn.execute(sa.text("SELECT config FROM model_profiles"))).scalar_one())
            version = json.loads(
                (await conn.execute(sa.text("SELECT config FROM model_profile_versions"))).scalar_one()
            )
        assert current == old_config
        assert version == old_config
    finally:
        await engine.dispose()


async def test_delegated_token_migration_upgrades_previous_head(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'delegated-tokens-upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0016_query_history_prompt')"))
        await run_schema_migrations(engine)
        columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("delegated_tokens")})
        assert columns == {
            "user_id",
            "proxy_name",
            "resource",
            "key_id",
            "ciphertext",
            "revision",
            "refresh_claimant",
            "refresh_claim_expires_at",
            "created_at",
            "updated_at",
        }
        primary_key = await _inspect(engine, lambda i: i.get_pk_constraint("delegated_tokens")["constrained_columns"])
        assert set(primary_key) == {"user_id", "proxy_name", "resource"}
        await run_schema_migrations(engine)
    finally:
        await engine.dispose()


async def test_external_mcp_tool_listing_migration_upgrades_previous_head(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'listings-upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0023_plugin_permissions')"))
        await run_schema_migrations(engine)
        table = "external_mcp_tool_listings"
        columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns(table)})
        assert columns == {c.name for c in SQLModel.metadata.tables[table].columns}
        primary_key = await _inspect(engine, lambda i: i.get_pk_constraint(table)["constrained_columns"])
        assert set(primary_key) == {"user_id", "proxy_name", "fingerprint"}
        await run_schema_migrations(engine)
    finally:
        await engine.dispose()


async def test_oauth_client_migration_upgrades_previous_head(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'oauth-clients-upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0017_delegated_tokens')"))
        await run_schema_migrations(engine)
        columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("oauth_clients")})
        assert columns == {"issuer", "client_id", "redirect_uri", "key_id", "ciphertext", "created_at"}
        primary_key = await _inspect(engine, lambda i: i.get_pk_constraint("oauth_clients")["constrained_columns"])
        assert set(primary_key) == {"issuer", "client_id"}
        await run_schema_migrations(engine)
    finally:
        await engine.dispose()


async def test_remediation_tracking_migration_upgrades_previous_head(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'remediation-upgrade.db'}")
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0018_oauth_clients')"))
        await run_schema_migrations(engine)
        await run_schema_migrations(engine)

        fork_pk = await _inspect(engine, lambda i: i.get_pk_constraint("remediation_forks")["constrained_columns"])
        assert set(fork_pk) == {"github_host", "repo", "fork_owner"}
        pr_columns = await _inspect(engine, lambda i: {c["name"] for c in i.get_columns("remediation_pull_requests")})
        assert {"remediation_id", "pr_number", "cve_ids", "state", "ci_fix_attempts", "superseded_by"} <= pr_columns
        pr_indexes = await _inspect(engine, lambda i: {x["name"] for x in i.get_indexes("remediation_pull_requests")})
        assert {"ix_remediation_pull_requests_dependency", "ix_remediation_pull_requests_state"} <= pr_indexes
        uniques = await _inspect(
            engine, lambda i: [u["column_names"] for u in i.get_unique_constraints("remediation_pull_requests")]
        )
        assert ["github_host", "repo", "pr_number"] in uniques
        event_indexes = await _inspect(engine, lambda i: {x["name"] for x in i.get_indexes("remediation_events")})
        assert "ix_remediation_events_remediation_id" in event_indexes
    finally:
        await engine.dispose()


async def test_fresh_and_upgraded_remediation_schemas_match(tmp_path):
    """The SQLModel tables and the 0019 revision describe the same schema (STO-004)."""

    def describe(inspector):
        return {
            table: (
                sorted((c["name"], c["nullable"]) for c in inspector.get_columns(table)),
                sorted(x["name"] for x in inspector.get_indexes(table)),
            )
            for table in ("remediation_forks", "remediation_pull_requests", "remediation_events")
        }

    fresh = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh-remediation.db'}")
    upgraded = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'upgraded-remediation.db'}")
    try:
        await run_schema_migrations(fresh)
        async with upgraded.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0018_oauth_clients')"))
        await run_schema_migrations(upgraded)
        assert await _inspect(fresh, describe) == await _inspect(upgraded, describe)
    finally:
        await fresh.dispose()
        await upgraded.dispose()


async def test_fresh_and_upgraded_graph_sync_schemas_match(tmp_path):
    """The SQLModel tables and the 0020 revision describe the same schema (STO-004)."""

    def describe(inspector):
        return {
            table: (
                sorted((c["name"], c["nullable"]) for c in inspector.get_columns(table)),
                inspector.get_pk_constraint(table)["constrained_columns"],
            )
            for table in ("graph_sync_outbox", "graph_sync_datasets")
        }

    fresh = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh-graph-sync.db'}")
    upgraded = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'upgraded-graph-sync.db'}")
    try:
        await run_schema_migrations(fresh)
        async with upgraded.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0019_remediation_tracking')"))
        await run_schema_migrations(upgraded)
        assert await _inspect(fresh, describe) == await _inspect(upgraded, describe)
    finally:
        await fresh.dispose()
        await upgraded.dispose()


async def test_fresh_and_upgraded_report_search_schemas_match(tmp_path):
    """The SQLModel table and the 0021 revision describe the same schema (STO-004)."""

    def describe(inspector):
        return (
            sorted((c["name"], c["nullable"]) for c in inspector.get_columns("report_search_chunks")),
            sorted(x["name"] for x in inspector.get_indexes("report_search_chunks")),
            sorted(
                (fk["referred_table"], tuple(fk["constrained_columns"]), (fk.get("options") or {}).get("ondelete"))
                for fk in inspector.get_foreign_keys("report_search_chunks")
            ),
        )

    fresh = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh-report-search.db'}")
    upgraded = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'upgraded-report-search.db'}")
    try:
        await run_schema_migrations(fresh)
        async with upgraded.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            await conn.execute(sa.text("INSERT INTO alembic_version VALUES ('0020_graph_sync')"))
        await run_schema_migrations(upgraded)
        assert await _inspect(fresh, describe) == await _inspect(upgraded, describe)
        assert (await _inspect(fresh, describe))[2] == [("reports", ("report_id",), "CASCADE")]
    finally:
        await fresh.dispose()
        await upgraded.dispose()


async def _database_at_0022(tmp_path, *statements: str):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'plugins-upgrade.db'}")
    await run_schema_migrations(engine)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("UPDATE alembic_version SET version_num = '0022_resource_search_vectors'"))
            for statement in statements:
                await conn.execute(sa.text(statement))
    except Exception:
        await engine.dispose()
        raise
    return engine


async def test_stored_roles_move_to_plugin_permissions(tmp_path):
    """A plugin permission needs both of the pair it replaces, so no role gains access."""
    roles = {
        "both": ["skillsets:read", "skills:read", "skillsets:write", "skills:write", "reports:read"],
        "skills_only": ["skills:write", "skills:render"],
        "already": ["plugins:read", "skillsets:read", "skills:read"],
        "unrelated": ["reports:read"],
    }
    engine = await _database_at_0022(tmp_path)
    try:
        async with engine.begin() as conn:
            for role_id, permissions in roles.items():
                values = {"id": role_id, "permissions": json.dumps(permissions)}
                await conn.execute(
                    sa.text(
                        "INSERT INTO roles (role_id, name, description, permissions, current_version, created_at, "
                        "updated_at, created_by) VALUES (:id, :id, '', :permissions, 1, 't', 't', 'u')"
                    ),
                    values,
                )
                await conn.execute(
                    sa.text(
                        "INSERT INTO role_versions (role_id, version, name, description, permissions, created_at, "
                        "created_by) VALUES (:id, 1, :id, '', :permissions, 't', 'u')"
                    ),
                    values,
                )

        await run_schema_migrations(engine)

        async with engine.connect() as conn:
            for table in ("roles", "role_versions"):
                rows = (await conn.execute(sa.text(f"SELECT role_id, permissions FROM {table}"))).all()  # noqa: S608
                assert {role_id: json.loads(stored) for role_id, stored in rows} == {
                    "both": ["reports:read", "plugins:read", "plugins:write"],
                    "skills_only": ["skills:render"],
                    "already": ["plugins:read"],
                    "unrelated": ["reports:read"],
                }
    finally:
        await engine.dispose()


async def test_skillsets_that_do_not_match_their_plugin_are_kept_and_named(tmp_path, caplog):
    """Every plugin here is newer than its skillset, which must not hide a difference."""
    plugin = (
        "INSERT INTO plugins (plugin_id, name, description, enabled, current_revision, package_digest, "
        "manifest, diagnostics, created_at, updated_at, created_by) "
        "VALUES ('{0}', '{0}', '{0}', {1}, 1, 'd', 'null', '[]', 't', '2026-09-09', 'u')"
    )
    published = (
        "INSERT INTO plugin_skills (plugin_id, skill_id, portable_name, title, description, template, parameters, "
        "triggers, allowed_tools, enabled, source_path, aliases, mcp_servers, revision, package_digest, has_scripts) "
        "VALUES ('{0}', '{1}', '{1}', '{1}', '{1}', '{2}', '[{{\"name\": \"p\", \"default\": null}}]', '[]', "
        "'[\"{3}\"]', 1, 's', '[]', '{{}}', 1, 'd', 0)"
    )
    legacy = (
        "INSERT INTO skills VALUES ('{1}', '{0}', '{1}', '', '{2}', '[{{\"name\": \"p\"}}]', '[]', "
        "'[\"{3}\"]', {4}, '2026-01-01')"
    )
    ours, packaged = "graph__query", "mcp__seizu__graph__query"
    engine = await _database_at_0022(
        tmp_path,
        "CREATE TABLE skillsets (skillset_id VARCHAR PRIMARY KEY, name VARCHAR, description VARCHAR, "
        "enabled BOOLEAN, updated_at VARCHAR)",
        "CREATE TABLE skills (skill_id VARCHAR PRIMARY KEY, skillset_id VARCHAR, name VARCHAR, description VARCHAR, "
        "template VARCHAR, parameters JSON, triggers JSON, tools_required JSON, enabled BOOLEAN, updated_at VARCHAR)",
        *(
            f"INSERT INTO skillsets VALUES ('{name}', '{name}', '', 1, '2026-01-01')"
            for name in ("same", "text", "tools", "bare", "default", "skill_off", "plugin_off", "extra", "orphan")
        ),
        *(plugin.format(name, 1) for name in ("same", "text", "tools", "bare", "default", "skill_off", "extra")),
        plugin.format("plugin_off", 0),
        legacy.format("same", "a", "Old skillsets__list.", ours, 1),
        published.format("same", "a", "Old skillsets__list.", packaged),
        legacy.format("text", "b", "newest", ours, 1),
        published.format("text", "b", "old", packaged),
        legacy.format("tools", "c", "x", ours, 1),
        published.format("tools", "c", "x", "mcp__seizu__skillsets__list"),
        legacy.format("bare", "f", "x", ours, 1),
        published.format("bare", "f", "x", ours),
        legacy.format("default", "g", "x", ours, 1).replace('"name": "p"', '"name": "p", "default": ""'),
        published.format("default", "g", "x", packaged),
        legacy.format("skill_off", "d", "x", ours, 0),
        published.format("skill_off", "d", "x", packaged),
        legacy.format("extra", "e", "x", ours, 1),
    )
    try:
        # Alembic's own logging setup must not decide whether this is seen.
        with caplog.at_level("WARNING"):
            await run_schema_migrations(engine)

        messages = [record.getMessage() for record in caplog.records]
        named = {m.split()[1]: m.split(": ", 1)[1].split(". ")[0] for m in messages if m.startswith("Skillset ")}
        assert named == {
            "bare": "they differ in skill f",
            "default": "they differ in skill g",
            "extra": "they differ in skill e",
            "orphan": "there is no such plugin",
            "plugin_off": "they differ in its description or whether it is on",
            "skill_off": "they differ in skill d",
            "text": "they differ in skill b",
            "tools": "they differ in skill c",
        }
        failing, hidden = [m for m in messages if m.startswith("Skill ")]
        assert "same__a" in failing and "that step will fail" in failing
        assert "tools__c" in hidden and "It is hidden" in hidden
        async with engine.connect() as conn:
            assert (
                await conn.execute(sa.text("SELECT template FROM skills WHERE skill_id = 'b'"))
            ).scalar() == "newest"
    finally:
        await engine.dispose()
