"""Add a full-text search column and index to each searchable record table.

PostgreSQL only, and inspector-guarded (STO-004): each table gets a generated
``search_vector`` over its name and description, weighted so a name outranks a
description, and a GIN index on it, which ``resource_search.py`` queries
(STO-020). The optional trigram indexes autocomplete uses are not created
here: they depend on an extension that may arrive later, so startup creates
them whenever it can (``report_store/search_indexes.py``).
"""

import sqlalchemy as sa
from alembic import op

revision = "0022_resource_search"
down_revision = "0021_report_search"
branch_labels = None
depends_on = None

_CONFIG = "'english'::regconfig"

#: Table -> (name column, description column or None). Must match ``SOURCES``
#: in ``reporting/services/report_store/resource_search.py``; a test holds them.
TABLES: dict[str, tuple[str, str | None]] = {
    "spaces": ("name", "description"),
    "subspaces": ("name", None),
    "scheduled_queries": ("name", None),
    "toolsets": ("name", "description"),
    "tools": ("name", "description"),
    "plugins": ("name", "description"),
    "plugin_skills": ("title", "description"),
    "scheduled_chats": ("name", "prompt"),
}


def _vector(name: str, text: str | None) -> str:
    vector = f"setweight(to_tsvector({_CONFIG}, coalesce({name}, '')), 'A')"
    if text:
        vector += f" || setweight(to_tsvector({_CONFIG}, coalesce({text}, '')), 'B')"
    return vector


def _index(table: str) -> str:
    return f"ix_{table}_search_vector"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table, (name, text) in TABLES.items():
        if table not in tables:
            continue
        columns = {column["name"] for column in inspector.get_columns(table)}
        if "search_vector" not in columns:
            op.execute(
                f"ALTER TABLE {table} ADD COLUMN search_vector tsvector "
                f"GENERATED ALWAYS AS ({_vector(name, text)}) STORED"
            )
        if _index(table) not in {index["name"] for index in inspector.get_indexes(table)}:
            op.execute(f"CREATE INDEX {_index(table)} ON {table} USING gin (search_vector)")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table in TABLES:
        if table not in tables:
            continue
        op.execute(f"DROP INDEX IF EXISTS {_index(table)}")
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS search_vector")
