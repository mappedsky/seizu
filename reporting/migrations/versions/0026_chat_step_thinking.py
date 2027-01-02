"""Store plan steps' thinking beside the conversation it belongs to (AGT-071).

Inspector-guarded: on a fresh database the baseline revision's
``SQLModel.metadata.create_all`` already creates the table and index (STO-004).
"""

import sqlalchemy as sa
from alembic import op

revision = "0026_chat_step_thinking"
down_revision = "0025_query_history_threads"
branch_labels = None
depends_on = None

_TABLE = "chat_step_thinking"
_INDEX = "ix_chat_step_thinking_run"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if _TABLE not in _tables():
        op.create_table(
            _TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("thread_id", sa.String(), nullable=False),
            sa.Column("run_id", sa.String(), nullable=False),
            sa.Column("step_id", sa.String(), nullable=False),
            sa.Column("detail_id", sa.String(), nullable=False),
            sa.Column("title", sa.String(), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("created_at", sa.String(), nullable=False),
        )
    if _INDEX not in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(_TABLE)}:
        op.create_index(_INDEX, _TABLE, ["user_id", "thread_id", "run_id", "step_id"])


def downgrade() -> None:
    if _TABLE in _tables():
        op.drop_table(_TABLE)
