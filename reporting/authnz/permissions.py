"""RBAC permission definitions for Seizu.

Defines granular permissions, built-in roles, and permission resolution logic.
"""

from enum import StrEnum
from typing import Any


class Permission(StrEnum):
    """Granular permission strings used throughout the application."""

    # Reports
    REPORTS_READ = "reports:read"
    REPORTS_WRITE = "reports:write"
    REPORTS_DELETE = "reports:delete"
    REPORTS_SET_DASHBOARD = "reports:set_dashboard"

    # Spaces. Sub-spaces deliberately reuse these rather than getting their own
    # subspaces:* tier: unlike a tool inside a toolset, a sub-space is only a
    # grouping label with no independent surface to gate.
    SPACES_READ = "spaces:read"
    SPACES_WRITE = "spaces:write"
    SPACES_DELETE = "spaces:delete"

    # Queries
    QUERY_EXECUTE = "query:execute"
    QUERY_VALIDATE = "query:validate"
    QUERY_HISTORY_READ = "query_history:read"

    # Chat
    CHAT_USE = "chat:use"
    CHAT_TOOLS_CALL = "chat:tools:call"
    CHAT_SKILLS_CALL = "chat:skills:call"
    # Allows running chat (interactive or headless) with action confirmations
    # bypassed.
    CHAT_BYPASS_PERMISSIONS = "chat:bypass_permissions"
    # Allows managing scheduled chats (recurring headless agent runs).
    CHAT_SCHEDULE = "chat:schedule"
    # Allows viewing every user's scheduled chats (and their runs/versions),
    # not just one's own. Mutations stay owner-only.
    CHAT_SCHEDULE_READ_ALL = "chat:schedule:read_all"

    # Toolsets
    TOOLSETS_READ = "toolsets:read"
    TOOLSETS_WRITE = "toolsets:write"
    TOOLSETS_DELETE = "toolsets:delete"

    # Tools
    TOOLS_READ = "tools:read"
    TOOLS_WRITE = "tools:write"
    TOOLS_DELETE = "tools:delete"
    TOOLS_CALL = "tools:call"

    # Skillsets
    SKILLSETS_READ = "skillsets:read"
    SKILLSETS_WRITE = "skillsets:write"
    SKILLSETS_DELETE = "skillsets:delete"

    # Skills
    SKILLS_READ = "skills:read"
    SKILLS_WRITE = "skills:write"
    SKILLS_DELETE = "skills:delete"
    SKILLS_RENDER = "skills:render"

    # Agent Plugins are the canonical skill package surface. Skillset/skill
    # permissions remain bidirectional aliases for one compatibility release.
    PLUGINS_READ = "plugins:read"
    PLUGINS_WRITE = "plugins:write"
    PLUGINS_DELETE = "plugins:delete"

    # Scheduled queries
    SCHEDULED_QUERIES_READ = "scheduled_queries:read"
    SCHEDULED_QUERIES_WRITE = "scheduled_queries:write"
    SCHEDULED_QUERIES_DELETE = "scheduled_queries:delete"

    # Canonical configurable workflows. The scheduled_queries:* values above
    # remain accepted aliases for one compatibility release.
    WORKFLOWS_READ = "workflows:read"
    WORKFLOWS_WRITE = "workflows:write"
    WORKFLOWS_DELETE = "workflows:delete"

    # Users
    USERS_READ = "users:read"

    # Roles (user-defined)
    ROLES_READ = "roles:read"
    ROLES_WRITE = "roles:write"
    ROLES_DELETE = "roles:delete"

    # Admin-managed chat model profiles
    MODEL_PROFILES_READ = "model_profiles:read"
    MODEL_PROFILES_WRITE = "model_profiles:write"
    MODEL_PROFILES_DELETE = "model_profiles:delete"

    # Sandbox delegation
    SANDBOX_DELEGATE = "sandbox:delegate"

    # Graph sync: which Seizu datasets are copied into the graph. Admin-only,
    # because enabling a dataset exposes it to everyone with graph access.
    GRAPH_SYNC_READ = "graph_sync:read"
    GRAPH_SYNC_WRITE = "graph_sync:write"


# ---------------------------------------------------------------------------
# Built-in role permission sets (hierarchical: Admin ⊇ Editor ⊇ Viewer)
# ---------------------------------------------------------------------------

VIEWER_PERMISSIONS: frozenset[Permission] = frozenset(
    {
        Permission.REPORTS_READ,
        Permission.SPACES_READ,
        Permission.TOOLSETS_READ,
        Permission.TOOLS_READ,
        Permission.TOOLS_CALL,
        Permission.SKILLSETS_READ,
        Permission.SKILLS_READ,
        Permission.SKILLS_RENDER,
        Permission.PLUGINS_READ,
        Permission.SCHEDULED_QUERIES_READ,
        Permission.WORKFLOWS_READ,
        Permission.CHAT_USE,
        Permission.USERS_READ,
        Permission.ROLES_READ,
    }
)

EDITOR_PERMISSIONS: frozenset[Permission] = frozenset(
    VIEWER_PERMISSIONS
    | {
        Permission.REPORTS_WRITE,
        Permission.REPORTS_DELETE,
        Permission.REPORTS_SET_DASHBOARD,
        # Editor, not Admin: creating a space creates a report, so gating
        # spaces above reports:write would let editors create reports but not
        # the containers to file them in.
        Permission.SPACES_WRITE,
        Permission.SPACES_DELETE,
        Permission.QUERY_EXECUTE,
        Permission.QUERY_VALIDATE,
        Permission.QUERY_HISTORY_READ,
        Permission.CHAT_TOOLS_CALL,
        Permission.CHAT_SKILLS_CALL,
        Permission.CHAT_BYPASS_PERMISSIONS,
        Permission.CHAT_SCHEDULE,
        Permission.SANDBOX_DELEGATE,
    }
)

ADMIN_PERMISSIONS: frozenset[Permission] = frozenset(
    EDITOR_PERMISSIONS
    | {
        Permission.SCHEDULED_QUERIES_WRITE,
        Permission.SCHEDULED_QUERIES_DELETE,
        Permission.WORKFLOWS_WRITE,
        Permission.WORKFLOWS_DELETE,
        Permission.TOOLSETS_WRITE,
        Permission.TOOLSETS_DELETE,
        Permission.TOOLS_WRITE,
        Permission.TOOLS_DELETE,
        Permission.SKILLSETS_WRITE,
        Permission.SKILLSETS_DELETE,
        Permission.SKILLS_WRITE,
        Permission.SKILLS_DELETE,
        Permission.PLUGINS_WRITE,
        Permission.PLUGINS_DELETE,
        Permission.CHAT_SCHEDULE_READ_ALL,
        Permission.ROLES_WRITE,
        Permission.ROLES_DELETE,
        Permission.MODEL_PROFILES_READ,
        Permission.MODEL_PROFILES_WRITE,
        Permission.MODEL_PROFILES_DELETE,
        Permission.GRAPH_SYNC_READ,
        Permission.GRAPH_SYNC_WRITE,
    }
)

# Maps built-in role names to their permission sets.
BUILTIN_ROLES: dict[str, frozenset[Permission]] = {
    "seizu-viewer": VIEWER_PERMISSIONS,
    "seizu-editor": EDITOR_PERMISSIONS,
    "seizu-admin": ADMIN_PERMISSIONS,
}

# All permissions — used in dev mode to grant full access.
ALL_PERMISSIONS: frozenset[str] = frozenset(p.value for p in Permission)


# ---------------------------------------------------------------------------
# Permission resolution
# ---------------------------------------------------------------------------


async def resolve_permissions(jwt_claims: dict[str, Any]) -> frozenset[str]:
    """Resolve a JWT payload to a set of permission strings.

    Reads RBAC_ROLE_CLAIM from the JWT claims. If the claim names a built-in
    role, returns that role's permissions directly with no store I/O. If it
    names a user-defined role, performs a single GetItem lookup by name.
    Falls back to RBAC_DEFAULT_ROLE when the claim is absent.
    """
    # Deferred imports to avoid circular dependency at module load time.
    from reporting import settings
    from reporting.services import report_store

    role_name = jwt_claims.get(settings.RBAC_ROLE_CLAIM) or settings.RBAC_DEFAULT_ROLE
    if not role_name:
        return frozenset()

    if role_name in BUILTIN_ROLES:
        return _expand_permission_aliases(frozenset(p.value for p in BUILTIN_ROLES[role_name]))

    # User-defined role: single lookup by name.
    role = await report_store.get_role_by_name(role_name)
    return _expand_permission_aliases(frozenset(role.permissions) if role else frozenset())


# Agent Plugins replaced skillsets and skills, so one plugin permission covers
# what two legacy permissions used to. Holding the canonical one therefore
# implies both legacy ones -- but the reverse needs *both*, because a role
# scoped to writing skills inside an existing skillset never had the authority
# to install a package, and must not acquire it by being renamed.
_PLUGIN_PERMISSION_ALIASES: dict[str, tuple[str, ...]] = {
    "plugins:read": ("skillsets:read", "skills:read"),
    "plugins:write": ("skillsets:write", "skills:write"),
    "plugins:delete": ("skillsets:delete", "skills:delete"),
}


def _expand_permission_aliases(permissions: frozenset[str]) -> frozenset[str]:
    expanded = set(_expand_workflow_permission_aliases(permissions))
    for canonical, legacy_values in _PLUGIN_PERMISSION_ALIASES.items():
        if canonical in expanded:
            expanded.update(legacy_values)
        elif all(value in expanded for value in legacy_values):
            expanded.add(canonical)
    return frozenset(expanded)


def expand_permission_aliases(permissions: frozenset[str]) -> frozenset[str]:
    """The permissions a stored permission list grants once aliases are applied."""
    return _expand_permission_aliases(permissions)


def _expand_workflow_permission_aliases(permissions: frozenset[str]) -> frozenset[str]:
    expanded = set(permissions)
    for suffix in ("read", "write", "delete"):
        legacy = f"scheduled_queries:{suffix}"
        canonical = f"workflows:{suffix}"
        if legacy in expanded or canonical in expanded:
            expanded.update((legacy, canonical))
    return frozenset(expanded)
