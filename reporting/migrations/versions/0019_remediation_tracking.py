"""Record the forks, pull requests and lifecycle events CVE remediation creates (WF-012).

Inspector-guarded: on a fresh database the baseline revision's
``SQLModel.metadata.create_all`` already creates these tables (STO-004).
"""

import sqlalchemy as sa
from alembic import op

revision = "0019_remediation_tracking"
down_revision = "0018_oauth_clients"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "remediation_forks" not in tables:
        op.create_table(
            "remediation_forks",
            sa.Column("github_host", sa.String(), primary_key=True),
            sa.Column("repo", sa.String(), primary_key=True),
            sa.Column("fork_owner", sa.String(), primary_key=True),
            sa.Column("fork_full_name", sa.String(), nullable=False),
            sa.Column("fork_github_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.Column("verified_at", sa.String(), nullable=False),
        )
    if "remediation_pull_requests" not in tables:
        op.create_table(
            "remediation_pull_requests",
            sa.Column("remediation_id", sa.String(), primary_key=True),
            sa.Column("github_host", sa.String(), nullable=False),
            sa.Column("repo", sa.String(), nullable=False),
            sa.Column("pr_number", sa.Integer(), nullable=False),
            sa.Column("pr_url", sa.String(), nullable=False),
            sa.Column("pr_node_id", sa.String(), nullable=False),
            sa.Column("base_branch", sa.String(), nullable=False),
            sa.Column("head_repo", sa.String(), nullable=False),
            sa.Column("head_branch", sa.String(), nullable=False),
            sa.Column("ecosystem", sa.String(), nullable=False),
            sa.Column("package", sa.String(), nullable=False),
            sa.Column("from_version", sa.String(), nullable=True),
            sa.Column("to_version", sa.String(), nullable=True),
            sa.Column("cve_ids", sa.JSON(), nullable=False),
            sa.Column("state", sa.String(), nullable=False),
            sa.Column("head_sha", sa.String(), nullable=False),
            sa.Column("ci_state", sa.String(), nullable=False),
            sa.Column("mergeable_state", sa.String(), nullable=False),
            sa.Column("ci_fix_attempts", sa.Integer(), nullable=False),
            sa.Column("ci_fix_head_sha", sa.String(), nullable=False),
            sa.Column("conflict_fix_attempts", sa.Integer(), nullable=False),
            sa.Column("rebased_onto_sha", sa.String(), nullable=False),
            sa.Column("base_sha_seen", sa.String(), nullable=False),
            sa.Column("creator_user_id", sa.String(), nullable=False),
            sa.Column("scheduled_query_id", sa.String(), nullable=False),
            sa.Column("workflow_id", sa.String(), nullable=False),
            sa.Column("workflow_run_id", sa.String(), nullable=False),
            sa.Column("activity_id", sa.String(), nullable=False),
            sa.Column("open_vulnerabilities_cypher", sa.String(), nullable=False),
            sa.Column("superseded_by", sa.String(), nullable=True),
            sa.Column("created_at", sa.String(), nullable=False),
            sa.Column("updated_at", sa.String(), nullable=False),
            sa.Column("closed_at", sa.String(), nullable=True),
            sa.Column("reconciled_at", sa.String(), nullable=True),
            sa.Column("run_watch_ended_at", sa.String(), nullable=True),
            sa.UniqueConstraint("github_host", "repo", "pr_number", name="uq_remediation_pull_requests_pr"),
        )
    indexes = (
        {index["name"] for index in inspector.get_indexes("remediation_pull_requests")}
        if ("remediation_pull_requests" in tables)
        else set()
    )
    if "ix_remediation_pull_requests_dependency" not in indexes:
        op.create_index(
            "ix_remediation_pull_requests_dependency",
            "remediation_pull_requests",
            ["github_host", "repo", "package"],
        )
    if "ix_remediation_pull_requests_state" not in indexes:
        op.create_index("ix_remediation_pull_requests_state", "remediation_pull_requests", ["state"])
    if "remediation_events" not in tables:
        op.create_table(
            "remediation_events",
            sa.Column("event_id", sa.String(), primary_key=True),
            sa.Column("remediation_id", sa.String(), nullable=False),
            sa.Column("kind", sa.String(), nullable=False),
            sa.Column("detail", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.String(), nullable=False),
        )
    event_indexes = (
        {index["name"] for index in inspector.get_indexes("remediation_events")}
        if ("remediation_events" in tables)
        else set()
    )
    if "ix_remediation_events_remediation_id" not in event_indexes:
        op.create_index("ix_remediation_events_remediation_id", "remediation_events", ["remediation_id", "created_at"])


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    for table in ("remediation_events", "remediation_pull_requests", "remediation_forks"):
        if table in tables:
            op.drop_table(table)
