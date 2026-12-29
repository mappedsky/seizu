import importlib

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

migration = importlib.import_module("reporting.migrations.versions.0025_query_history_threads")


async def test_each_existing_entry_becomes_a_query_with_a_visible_title():
    engine = sa.create_engine("sqlite://")
    rows = [
        ("h1", " " * 201 + "RETURN 1", None),
        ("h2", "RETURN 2", "\n\t two of them "),
        ("h3", "\n\nRETURN 3", " \n "),
        ("h4", "x" * 300, ""),
    ]
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE query_history (history_id TEXT, user_id TEXT, query TEXT, prompt TEXT, executed_at TEXT)"
            )
        )
        for history_id, query, prompt in rows:
            connection.execute(
                sa.text("INSERT INTO query_history VALUES (:h, 'u', :q, :p, '2024-01-01')"),
                {"h": history_id, "q": query, "p": prompt},
            )
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()  # guarded, so a second pass adds nothing
        titles = connection.execute(
            sa.text("SELECT thread_id, title FROM query_history_threads ORDER BY thread_id")
        ).all()
        threads = connection.execute(sa.text("SELECT thread_id FROM query_history ORDER BY history_id")).scalars().all()
    engine.dispose()

    assert [tuple(row) for row in titles] == [
        ("h1", "RETURN 1"),
        ("h2", "two of them"),
        ("h3", "RETURN 3"),
        ("h4", "x" * 200),
    ]
    assert threads == ["h1", "h2", "h3", "h4"]
