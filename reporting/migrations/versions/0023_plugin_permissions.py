"""Move stored roles from skillset permissions to plugin permissions.

A plugin permission is granted only where the role held both of the pair it
replaces, which is what those two already amounted to (STO-022). Data only, and
safe to run again.

The skillset and skill tables are left in place and are no longer read. Any
skillset that does not match its plugin is named in the log, because an edit
that never reached the plugin exists only in that table. So is any installed skill that
still names a removed ``skillsets__*`` tool: one that declares it is hidden, and
one that only mentions it in its instructions gives a step that fails.
"""

import json
import logging
import re
from typing import Any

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


def _json(stored: Any) -> Any:
    return json.loads(stored) if isinstance(stored, str) else (stored or [])


def _packaged_tool(name: str) -> str:
    """A skillset's tool name as its package would spell it.

    Only for the skillset side: a bare name in a package means a tool of whoever
    runs it, not Seizu's.
    """
    if name.startswith(("mcp__", "ext__")) or not re.match(r"^[a-z][a-z0-9_]*__[a-z0-9_]+$", name):
        return name
    return f"mcp__seizu__{name}"


def _parameters(stored: Any) -> list[dict[str, Any]]:
    # An empty default is not a missing one: it satisfies a required parameter.
    return [{key: value for key, value in item.items() if value is not None} for item in _json(stored)]


def _report_unpublished_skillsets(bind: sa.Connection) -> None:
    # Compared by content: turning a plugin on or off moves its updated_at too,
    # so a later timestamp does not show that it holds the skillset's edits.
    plugins = {
        row.plugin_id: (row.description, bool(row.enabled))
        for row in bind.execute(sa.text("SELECT plugin_id, description, enabled FROM plugins"))
    }
    published: dict[str, dict[str, Any]] = {}
    for row in bind.execute(sa.text("SELECT * FROM plugin_skills")):
        published.setdefault(row.plugin_id, {})[row.skill_id] = (
            row.title,
            row.description,
            row.template,
            _parameters(row.parameters),
            _json(row.triggers),
            sorted(set(_json(row.allowed_tools))),
            bool(row.enabled),
        )
    edited: dict[str, dict[str, Any]] = {}
    for row in bind.execute(sa.text("SELECT * FROM skills")):
        edited.setdefault(row.skillset_id, {})[row.skill_id] = (
            row.name,
            row.description or row.name,
            row.template.lstrip("\r\n"),
            _parameters(row.parameters),
            _json(row.triggers),
            sorted({_packaged_tool(name) for name in _json(row.tools_required)}),
            bool(row.enabled),
        )
    for row in bind.execute(sa.text("SELECT * FROM skillsets ORDER BY skillset_id")):
        skillset_id = row.skillset_id
        if skillset_id not in plugins:
            difference = "there is no such plugin"
        else:
            ours, theirs = edited.get(skillset_id, {}), published.get(skillset_id, {})
            parts = [f"skill {key}" for key in sorted({*ours, *theirs}) if ours.get(key) != theirs.get(key)]
            if (row.description or row.name, bool(row.enabled)) != plugins[skillset_id]:
                parts.insert(0, "its description or whether it is on")
            if not parts:
                continue
            difference = f"they differ in {', '.join(parts)}"
        logger.warning(
            "Skillset %s does not match the plugin of the same ID: %s. Skillsets are no longer read; if the "
            "skillset has the newer text, copy it from the skillsets and skills tables. See the upgrade notes.",
            skillset_id,
            difference,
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
