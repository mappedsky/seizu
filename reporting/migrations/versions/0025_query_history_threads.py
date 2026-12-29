"""Group query history entries under the console query they are runs of.

Every existing entry becomes a query of its own, keyed by its history id.

Inspector-guarded: on a fresh database the baseline revision's
``SQLModel.metadata.create_all`` already creates the table, column and indexes
(STO-004).
"""

import sqlalchemy as sa
from alembic import op

revision = "0025_query_history_threads"
down_revision = "0024_external_mcp_tool_listings"
branch_labels = None
depends_on = None

_THREADS = "query_history_threads"
_THREADS_INDEX = "ix_query_history_threads_user_updated"
_ENTRIES_INDEX = "ix_query_history_user_thread"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str | None]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    if _THREADS not in _tables():
        op.create_table(
            _THREADS,
            sa.Column("user_id", sa.String(), primary_key=True),
            sa.Column("thread_id", sa.String(), primary_key=True),
            sa.Column("title", sa.String(), nullable=False),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.Column("updated_at", sa.String(), nullable=False),
        )
    if _THREADS_INDEX not in _indexes(_THREADS):
        op.create_index(_THREADS_INDEX, _THREADS, ["user_id", "updated_at"])

    if "query_history" not in _tables():
        return
    if "thread_id" not in _columns("query_history"):
        op.add_column("query_history", sa.Column("thread_id", sa.String(), nullable=True))
    # Trimmed and bounded as the store does for a title it derives itself.
    op.execute(
        sa.text(
            "INSERT INTO query_history_threads (user_id, thread_id, title, created_at, updated_at) "
            "SELECT user_id, history_id, "
            "substr(trim(coalesce(nullif(trim(prompt, :blank), ''), query), :blank), 1, 200), executed_at, executed_at "
            "FROM query_history WHERE thread_id IS NULL"
        ).bindparams(sa.bindparam("blank", " \t\n\r\f\v", sa.Text()))
    )
    op.execute(sa.text("UPDATE query_history SET thread_id = history_id WHERE thread_id IS NULL"))
    if _ENTRIES_INDEX not in _indexes("query_history"):
        op.create_index(_ENTRIES_INDEX, "query_history", ["user_id", "thread_id"])


def downgrade() -> None:
    if "query_history" in _tables():
        if _ENTRIES_INDEX in _indexes("query_history"):
            op.drop_index(_ENTRIES_INDEX, table_name="query_history")
        if "thread_id" in _columns("query_history"):
            op.drop_column("query_history", "thread_id")
    if _THREADS in _tables():
        op.drop_table(_THREADS)
