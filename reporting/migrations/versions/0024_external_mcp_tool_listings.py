"""Store each user's external MCP tool listings, shared by every process.

Inspector-guarded: on a fresh database the baseline revision's
``SQLModel.metadata.create_all`` already creates the table (STO-004).
"""

import sqlalchemy as sa
from alembic import op

revision = "0024_external_mcp_tool_listings"
down_revision = "0023_plugin_permissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "external_mcp_tool_listings" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "external_mcp_tool_listings",
            sa.Column("user_id", sa.String(), primary_key=True),
            sa.Column("proxy_name", sa.String(), primary_key=True),
            sa.Column("fingerprint", sa.String(), primary_key=True),
            sa.Column("listing_json", sa.Text(), nullable=True),
            sa.Column("fetched_at", sa.Integer(), nullable=True),
            sa.Column("failed_at", sa.Integer(), nullable=True),
            sa.Column("refresh_claimant", sa.String(), nullable=True),
            sa.Column("refresh_claim_expires_at", sa.Integer(), nullable=True),
            sa.Column("updated_at", sa.Integer(), nullable=False),
        )


def downgrade() -> None:
    if "external_mcp_tool_listings" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("external_mcp_tool_listings")
