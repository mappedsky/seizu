"""Move stored roles from skillset permissions to plugin permissions.

A plugin permission is granted only where the role held both of the pair it
replaces, which is what those two already amounted to (STO-022). Data only, and
safe to run again.

The skillset and skill tables are left in place and are no longer read. Any
skillset whose latest edit never reached its plugin is named in the log, because
that table is the only place the edit exists. So is any installed skill that
still names a removed ``skillsets__*`` tool: one that declares it is hidden, and
one that only mentions it in its instructions gives a step that fails.
"""

import json
import logging

import sqlalchemy as sa
from alembic import op

revision = "0023_plugin_permissions"
down_revision = "0022_resource_search_vectors"
branch_labels = None
depends_on = None

logger = logging.getLogger(__name__)


def convert(permissions: list[str]) -> list[str]:
    held = set(permissions)
    removed = {f"{kind}:{action}" for kind in ("skillsets", "skills") for action in ("read", "write", "delete")}
    result = [item for item in permissions if item not in removed]
    for action in ("read", "write", "delete"):
        plugin = f"plugins:{action}"
        if plugin not in held and {f"skillsets:{action}", f"skills:{action}"} <= held:
            result.append(plugin)
    return result


def _convert_table(bind: sa.Connection, table: str, key: str) -> None:
    rows = bind.execute(sa.text(f"SELECT {key}, permissions FROM {table}")).all()  # noqa: S608
    for row_id, stored in rows:
        permissions = json.loads(stored) if isinstance(stored, str) else (stored or [])
        converted = convert(permissions)
        if converted != permissions:
            bind.execute(
                sa.text(f"UPDATE {table} SET permissions = CAST(:value AS JSON) WHERE {key} = :id")  # noqa: S608
                if bind.dialect.name == "postgresql"
                else sa.text(f"UPDATE {table} SET permissions = :value WHERE {key} = :id"),  # noqa: S608
                {"value": json.dumps(converted), "id": row_id},
            )


def _report_unpublished_skillsets(bind: sa.Connection) -> None:
    # Publishing from a skillset always stamped the plugin after the edit, so a
    # later edit on the skillset side is one the plugin never received.
    stale = bind.execute(
        sa.text(
            """
            SELECT s.skillset_id FROM skillsets s
            LEFT JOIN plugins p ON p.plugin_id = s.skillset_id
            WHERE p.plugin_id IS NULL
               OR s.updated_at > p.updated_at
               OR EXISTS (SELECT 1 FROM skills k WHERE k.skillset_id = s.skillset_id AND k.updated_at > p.updated_at)
            ORDER BY s.skillset_id
            """
        )
    ).scalars()
    for skillset_id in stale:
        logger.warning(
            "Skillset %s has changes that are not in a plugin of the same ID. Skillsets are no longer read; "
            "its text is still in the skillsets and skills tables. See the upgrade notes.",
            skillset_id,
        )


def _report_removed_tools(bind: sa.Connection) -> None:
    rows = bind.execute(
        sa.text("SELECT plugin_id, skill_id, allowed_tools, template FROM plugin_skills ORDER BY plugin_id, skill_id")
    ).all()
    for plugin_id, skill_id, stored, template in rows:
        if "mcp__seizu__skillsets__" in (stored if isinstance(stored, str) else json.dumps(stored)):
            effect = "It is hidden until its allowed-tools name the plugins__* tools instead."
        elif "skillsets__" in template:
            effect = (
                "Its instructions name the tool, so that step will fail until they name the plugins__* tool instead."
            )
        else:
            continue
        logger.warning(
            "Skill %s__%s uses a skillsets__* tool, which was removed. %s See the upgrade notes.",
            plugin_id,
            skill_id,
            effect,
        )


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "roles" in tables:
        _convert_table(bind, "roles", "role_id")
    if "role_versions" in tables:
        _convert_table(bind, "role_versions", "id")
    if {"skillsets", "skills", "plugins"} <= tables:
        _report_unpublished_skillsets(bind)
    if "plugin_skills" in tables:
        _report_removed_tools(bind)


def downgrade() -> None:
    raise NotImplementedError("Forward-only: restore from a backup")
