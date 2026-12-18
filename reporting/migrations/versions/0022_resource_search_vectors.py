"""Add a stored full-text vector to each searched record table, kept by a trigger.

PostgreSQL only, and inspector-guarded (STO-004). Each table gets a nullable
``search_vector`` column, which adds no data and so rewrites nothing, and a
trigger that sets it on every insert and on every update of the columns it is
built from. Existing rows are filled after startup, in batches, and the GIN
index built concurrently, by ``report_store/search_indexes.py`` (STO-021).
"""

import sqlalchemy as sa
from alembic import op

revision = "0022_resource_search_vectors"
down_revision = "0021_report_search"
branch_labels = None
depends_on = None

#: Table -> (name column, description column or None). Frozen here; must
#: match ``search_indexes.SEARCH_COLUMNS``, which a test holds.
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
#: Must match ``search_indexes.SEARCH_CONFIG``, ``NAME_CHARS`` and ``TEXT_CHARS``.
CONFIG = "english"
NAME_CHARS = 1_000
TEXT_CHARS = 20_000

FUNCTION = "seizu_search_vector"


def _trigger(table: str) -> str:
    return f"{table}_search_vector"


def _trigger_function(table: str) -> str:
    return f"seizu_{table}_search_vector"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # Qualified in the trigger bodies, which run under the writer's search path.
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {schema}.{FUNCTION}(name text, description text) RETURNS tsvector
        LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT setweight(to_tsvector('{CONFIG}'::regconfig, left(coalesce(name, ''), {NAME_CHARS})), 'A')
                || setweight(to_tsvector('{CONFIG}'::regconfig, left(coalesce(description, ''), {TEXT_CHARS})), 'B')
        $$
        """
    )
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table, (name, description) in TABLES.items():
        if table not in tables:
            continue
        if "search_vector" not in {column["name"] for column in inspector.get_columns(table)}:
            op.execute(f"ALTER TABLE {table} ADD COLUMN search_vector tsvector")
        text_value = f"NEW.{description}" if description else "NULL"
        op.execute(
            f"""
            CREATE OR REPLACE FUNCTION {schema}.{_trigger_function(table)}() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                NEW.search_vector := {schema}.{FUNCTION}(NEW.{name}, {text_value});
                RETURN NEW;
            END
            $$
            """
        )
        columns = ", ".join(c for c in (name, description) if c)
        op.execute(f"DROP TRIGGER IF EXISTS {_trigger(table)} ON {table}")
        op.execute(
            f"CREATE TRIGGER {_trigger(table)} BEFORE INSERT OR UPDATE OF {columns} ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {schema}.{_trigger_function(table)}()"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    tables = set(sa.inspect(bind).get_table_names())
    for table in TABLES:
        if table in tables:
            op.execute(f"DROP TRIGGER IF EXISTS {_trigger(table)} ON {table}")
            op.execute(f"DROP INDEX IF EXISTS ix_{table}_search_vector")
            op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS search_vector")
        op.execute(f"DROP FUNCTION IF EXISTS {_trigger_function(table)}()")
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}(text, text)")
