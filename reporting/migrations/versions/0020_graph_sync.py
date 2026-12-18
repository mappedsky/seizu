"""Add the graph sync outbox and per-dataset switches.

Inspector-guarded: on a fresh database the baseline revision's
``SQLModel.metadata.create_all`` already creates these tables (STO-004).
"""

import sqlalchemy as sa
from alembic import op

revision = "0020_graph_sync"
down_revision = "0019_remediation_tracking"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "graph_sync_outbox" not in tables:
        op.create_table(
            "graph_sync_outbox",
            sa.Column("event_id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("entity_type", sa.String(), nullable=False),
            sa.Column("entity_id", sa.String(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_error", sa.String(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
        )
    if "graph_sync_datasets" not in tables:
        op.create_table(
            "graph_sync_datasets",
            sa.Column("dataset", sa.String(), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("acknowledged_by", sa.String(), nullable=True),
            sa.Column("acknowledged_at", sa.String(), nullable=True),
            sa.Column("updated_at", sa.String(), nullable=False),
            sa.Column("updated_by", sa.String(), nullable=False),
            sa.Column("last_reconciled_at", sa.String(), nullable=True),
            sa.Column("last_error", sa.String(), nullable=True),
            sa.Column("node_count", sa.Integer(), nullable=True),
        )


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    for table in ("graph_sync_datasets", "graph_sync_outbox"):
        if table in tables:
            op.drop_table(table)
