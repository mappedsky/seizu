"""Add report full-text search rows.

Inspector-guarded: on a fresh database the baseline revision's
``SQLModel.metadata.create_all`` already creates the table, so each piece is
checked separately (STO-004). The generated ``search_vector`` column and its GIN
index exist on PostgreSQL only. Rows are filled at startup, not here: the
extractor is application code (``reporting/services/report_text.py``).
"""

import sqlalchemy as sa
from alembic import op

revision = "0021_report_search"
down_revision = "0020_graph_sync"
branch_labels = None
depends_on = None

_TABLE = "report_search_chunks"
_REPORT_INDEX = "ix_report_search_chunks_report_id"
_VECTOR_INDEX = "ix_report_search_chunks_search_vector"

# Weighted so a report's name outranks its headings and captions, which
# outrank prose, which outranks Cypher. The configuration must match
# REPORT_SEARCH_CONFIG in reporting/services/report_store/sql.py.
_SEARCH_VECTOR = """
setweight(to_tsvector('english'::regconfig, coalesce(heading, '')), 'B')
|| setweight(
    to_tsvector('english'::regconfig, text),
    CASE kind
        WHEN 'name' THEN 'A'::"char"
        WHEN 'markdown' THEN 'C'::"char"
        WHEN 'cypher' THEN 'D'::"char"
        ELSE 'B'::"char"
    END
)
"""


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _TABLE not in inspector.get_table_names():
        op.create_table(
            _TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "report_id",
                sa.String(),
                sa.ForeignKey("reports.report_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("ordinal", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(), nullable=False),
            sa.Column("heading", sa.Text(), nullable=True),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("index_version", sa.String(), nullable=False),
        )
        inspector = sa.inspect(bind)
    indexes = {index["name"] for index in inspector.get_indexes(_TABLE)}
    if _REPORT_INDEX not in indexes:
        op.create_index(_REPORT_INDEX, _TABLE, ["report_id"])
    if bind.dialect.name != "postgresql":
        return
    columns = {column["name"] for column in inspector.get_columns(_TABLE)}
    if "search_vector" not in columns:
        op.execute(
            f"ALTER TABLE {_TABLE} ADD COLUMN search_vector tsvector GENERATED ALWAYS AS ({_SEARCH_VECTOR}) STORED"
        )
    if _VECTOR_INDEX not in indexes:
        op.execute(f"CREATE INDEX {_VECTOR_INDEX} ON {_TABLE} USING gin (search_vector)")


def downgrade() -> None:
    if _TABLE in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table(_TABLE)
