"""Built-in ``plugins__*`` tools: Agent Plugin packages, and the skills inside them.

The skill tools edit a package's own files and publish the result as its next
revision (``plugin_authoring``), so what they save is what the plugin editor
shows and what chat runs.
"""

import base64
from typing import Any

from pydantic import BaseModel, Field, field_validator

from reporting.authnz import CurrentUser
from reporting.authnz.permissions import Permission
from reporting.schema.confirmations import ActionConfirmationTarget
from reporting.schema.mcp_config import ToolParamDef, render_skill_parts, validate_mcp_slug_component
from reporting.schema.plugins import PluginCreateRequest
from reporting.services import plugin_authoring, plugin_packages, report_store
from reporting.services.mcp_builtins.base import BuiltinGroup, BuiltinTool, ConfirmationResolver, model_input_schema
from reporting.services.report_store.base import PluginRevisionConflict

GROUP = "plugins"

_CONFLICT = {"error": "The plugin changed while this edit was being made. Read it again and retry."}


class _SkillFields(BaseModel):
    title: str | None = Field(default=None, description="Display name. Defaults to one made from the skill ID.")
    triggers: list[str] | None = Field(default=None, description="Phrases that should bring this skill to mind.")
    parameters: list[ToolParamDef] | None = Field(default=None, description="Arguments the skill accepts.")
    allowed_tools: list[str] | None = Field(
        default=None,
        description=(
            "Every tool the skill needs. Name Seizu's as listed, such as graph__query; name another server's "
            "mcp__<server>__<tool>, which the package's mcp.json may also have to declare."
        ),
    )
    comment: str | None = Field(default=None, description="Why this revision was made.")


class _CreateSkill(_SkillFields):
    skill_id: str = Field(description="lower_snake_case, at most 31 characters.")
    description: str = Field(min_length=1, max_length=1024, description="What the skill does and when to use it.")
    template: str = Field(min_length=1, description="The skill's instructions: the body of its SKILL.md.")

    @field_validator("skill_id")
    @classmethod
    def validate_skill_id(cls, value: str) -> str:
        return validate_mcp_slug_component(value)


class _UpdateSkill(_SkillFields):
    description: str | None = Field(default=None, min_length=1, max_length=1024)
    template: str | None = Field(default=None, min_length=1, description="Replaces the body of SKILL.md.")


class _UpdatePlugin(BaseModel):
    description: str | None = None
    version: str | None = Field(default=None, description="Package version, such as 1.1.0.")
    comment: str | None = None


def _user_id(current: CurrentUser | None) -> str:
    if current is None:
        raise RuntimeError("No current user on the request context")
    return current.user.user_id


def _confirm(action: str, resource_type: str = "plugin") -> ConfirmationResolver:
    async def resolve(args: dict[str, Any], current: CurrentUser | None) -> ActionConfirmationTarget:
        resource_id = str(args.get("plugin_id") or args.get("name") or "package")
        if resource_type == "skill":
            resource_id = f"{resource_id}__{args.get('skill_id', 'new')}"
        return ActionConfirmationTarget(action=action, resource_type=resource_type, resource_id=resource_id)

    return resolve


async def _list(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    return {"plugins": [item.model_dump() for item in await report_store.list_plugins()]}


async def _get(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    item = await report_store.get_plugin(args["plugin_id"])
    return item.model_dump() if item else {"error": "Plugin not found"}


def _package_files(args: dict[str, Any]) -> list[Any]:
    try:
        return plugin_packages.files_from_zip(base64.b64decode(args["package_base64"], validate=True))
    except (KeyError, ValueError) as exc:
        raise ValueError(f"Invalid package: {exc}") from exc


async def _validate(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    return plugin_packages.parse_package(_package_files(args)).response().model_dump(mode="json")


async def _install(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    try:
        item = await plugin_authoring.publish_package(_package_files(args), _user_id(current), args.get("comment"))
    except plugin_authoring.InvalidPackage as exc:
        return exc.response.model_dump(mode="json")
    return item.model_dump()


async def _create(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    body = PluginCreateRequest.model_validate(args)
    try:
        item = await plugin_authoring.create_plugin(body.name, body.description, body.version, _user_id(current))
    except ValueError as exc:
        return {"error": str(exc)}
    return item.model_dump()


async def _update(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    body = _UpdatePlugin.model_validate({key: value for key, value in args.items() if key != "plugin_id"})
    try:
        item = await plugin_authoring.update_plugin(args["plugin_id"], _user_id(current), **body.model_dump())
    except PluginRevisionConflict:
        return _CONFLICT
    except ValueError as exc:
        return {"error": str(exc)}
    return item.model_dump()


async def _set_enabled(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    item = await report_store.set_plugin_enabled(args["plugin_id"], args["enabled"], _user_id(current))
    return item.model_dump() if item else {"error": "Plugin not found"}


async def _delete(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    if not await report_store.delete_plugin(args["plugin_id"]):
        return {"error": "Plugin not found"}
    return {"plugin_id": args["plugin_id"], "deleted": True}


async def _versions(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    if not await report_store.get_plugin(args["plugin_id"]):
        return {"error": "Plugin not found"}
    return {"versions": [item.model_dump() for item in await report_store.list_plugin_versions(args["plugin_id"])]}


async def _skills(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    if not await report_store.get_plugin(args["plugin_id"]):
        return {"error": "Plugin not found"}
    return {"skills": [item.model_dump() for item in await report_store.list_plugin_skills(args["plugin_id"])]}


async def _get_skill(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    skill = await plugin_authoring.get_skill(args["plugin_id"], args["skill_id"], args.get("revision"))
    if skill is None:
        return {"error": "Plugin skill not found"}
    # `enabled` belongs to the installed skill, not to a revision of the package.
    return skill.model_dump(exclude={"enabled", "disabled_reason"} if args.get("revision") is not None else None)


async def _unknown_tools(allowed_tools: list[str]) -> list[str]:
    """Which of Seizu's own tools named here don't exist. Such a skill would be hidden."""
    from reporting.services.mcp_builtins import registered_tool_names

    unknown: list[str] = []
    for entry in plugin_packages.allowed_tool_entries(allowed_tools):
        ref = plugin_packages.mcp_tool_ref(entry)
        if ref is None or ref[0] != plugin_packages.SEIZU_MCP_SERVER_NAME or ref[1] in registered_tool_names():
            continue
        toolset_id, _, tool_id = ref[1].partition("__")
        tool = await report_store.get_tool(tool_id)
        if tool is None or tool.toolset_id != toolset_id:
            unknown.append(entry)
    return unknown


async def _save_skill(
    args: dict[str, Any], current: CurrentUser | None, body: _CreateSkill | _UpdateSkill, *, create: bool
) -> dict[str, Any]:
    if unknown := await _unknown_tools(body.allowed_tools or []):
        return {"error": f"No such tool: {', '.join(unknown)}. Nothing was saved."}
    try:
        skill, warnings = await plugin_authoring.save_skill(
            args["plugin_id"],
            args["skill_id"],
            _user_id(current),
            create=create,
            title=body.title,
            description=body.description,
            template=body.template,
            parameters=body.parameters,
            triggers=body.triggers,
            allowed_tools=body.allowed_tools,
            comment=body.comment,
        )
    except PluginRevisionConflict:
        return _CONFLICT
    except ValueError as exc:
        return {"error": str(exc)}
    return {**skill.model_dump(), **({"warnings": warnings} if warnings else {})}


async def _create_skill(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    body = _CreateSkill.model_validate({key: value for key, value in args.items() if key != "plugin_id"})
    return await _save_skill(args, current, body, create=True)


async def _update_skill(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    body = _UpdateSkill.model_validate(
        {key: value for key, value in args.items() if key not in ("plugin_id", "skill_id")}
    )
    return await _save_skill(args, current, body, create=False)


async def _delete_skill(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    try:
        deleted = await plugin_authoring.delete_skill(
            args["plugin_id"], args["skill_id"], _user_id(current), args.get("comment")
        )
    except PluginRevisionConflict:
        return _CONFLICT
    except ValueError as exc:
        return {"error": str(exc)}
    if not deleted:
        return {"error": "Plugin skill not found"}
    return {"plugin_id": args["plugin_id"], "skill_id": args["skill_id"], "deleted": True}


async def _render_skill(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    skill = await report_store.get_plugin_skill(args["plugin_id"], args["skill_id"])
    if skill is None:
        return {"error": "Plugin skill not found"}
    prompt, errors = render_skill_parts(
        skill.parameters, skill.template, args.get("arguments") or {}, skill.triggers, skill.allowed_tools
    )
    return {"text": prompt.text} if prompt else {"errors": errors}


async def _set_skill_enabled(args: dict[str, Any], current: CurrentUser | None) -> dict[str, Any]:
    item = await report_store.set_plugin_skill_enabled(args["plugin_id"], args["skill_id"], args["enabled"])
    return item.model_dump() if item else {"error": "Plugin skill not found"}


_PLUGIN_ID: dict[str, Any] = {"plugin_id": {"type": "string"}}
_SKILL_ID: dict[str, Any] = {**_PLUGIN_ID, "skill_id": {"type": "string"}}


def _schema(properties: dict[str, Any], *optional: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": [name for name in properties if name not in optional],
    }


_PACKAGE_SCHEMA = _schema(
    {
        "package_base64": {"type": "string", "description": "A ZIP package encoded as base64."},
        "comment": {"type": "string"},
    },
    "comment",
)
_READ = [Permission.PLUGINS_READ.value]
_WRITE = [Permission.PLUGINS_WRITE.value]

GROUP_DEF = BuiltinGroup(
    name=GROUP,
    tools=[
        BuiltinTool(
            name="plugins__list",
            group=GROUP,
            description="List installed Agent Plugins.",
            input_schema={"type": "object", "properties": {}},
            required_permissions=_READ,
            handler=_list,
            collection_key="plugins",
        ),
        BuiltinTool(
            name="plugins__get",
            group=GROUP,
            description="Get an installed Agent Plugin.",
            input_schema=_schema(_PLUGIN_ID),
            required_permissions=_READ,
            handler=_get,
        ),
        BuiltinTool(
            name="plugins__validate",
            group=GROUP,
            description="Validate an Agent Plugins 1.0.0 ZIP package.",
            input_schema=_PACKAGE_SCHEMA,
            required_permissions=_READ,
            handler=_validate,
        ),
        BuiltinTool(
            name="plugins__install",
            group=GROUP,
            description="Install or update an Agent Plugin ZIP package.",
            input_schema=_PACKAGE_SCHEMA,
            required_permissions=_WRITE,
            handler=_install,
            requires_user=True,
            confirmation=_confirm("install"),
        ),
        BuiltinTool(
            name="plugins__create",
            group=GROUP,
            description=(
                "Create an empty Agent Plugin to add skills to. The name is lower-case words separated by hyphens; "
                "the plugin ID is the same with underscores."
            ),
            input_schema=model_input_schema(PluginCreateRequest),
            required_permissions=_WRITE,
            handler=_create,
            requires_user=True,
            confirmation=_confirm("create"),
        ),
        BuiltinTool(
            name="plugins__update",
            group=GROUP,
            description="Change an Agent Plugin's description or package version. Fields left out keep their value.",
            input_schema=model_input_schema(
                _UpdatePlugin, extra_properties=_PLUGIN_ID, extra_required=list(_PLUGIN_ID)
            ),
            required_permissions=_WRITE,
            handler=_update,
            requires_user=True,
            confirmation=_confirm("update"),
        ),
        BuiltinTool(
            name="plugins__set_enabled",
            group=GROUP,
            description="Enable or disable an installed Agent Plugin.",
            input_schema=_schema({**_PLUGIN_ID, "enabled": {"type": "boolean"}}),
            required_permissions=_WRITE,
            handler=_set_enabled,
            requires_user=True,
            confirmation=_confirm("update"),
        ),
        BuiltinTool(
            name="plugins__delete",
            group=GROUP,
            description="Delete an installed Agent Plugin, its skills and its history.",
            input_schema=_schema(_PLUGIN_ID),
            required_permissions=[Permission.PLUGINS_DELETE.value],
            handler=_delete,
            confirmation=_confirm("delete"),
        ),
        BuiltinTool(
            name="plugins__list_versions",
            group=GROUP,
            description="List an Agent Plugin's revisions. Every change to a skill is a revision of its plugin.",
            input_schema=_schema(_PLUGIN_ID),
            required_permissions=_READ,
            handler=_versions,
            collection_key="versions",
        ),
        BuiltinTool(
            name="plugins__list_skills",
            group=GROUP,
            description="List the skills in an Agent Plugin's current revision.",
            input_schema=_schema(_PLUGIN_ID),
            required_permissions=_READ,
            handler=_skills,
            collection_key="skills",
        ),
        BuiltinTool(
            name="plugins__get_skill",
            group=GROUP,
            description="Return one skill of an Agent Plugin, as it is now or as a past revision had it.",
            input_schema=_schema({**_SKILL_ID, "revision": {"type": "integer", "minimum": 1}}, "revision"),
            required_permissions=_READ,
            handler=_get_skill,
        ),
        BuiltinTool(
            name="plugins__create_skill",
            group=GROUP,
            description="Add a skill to an Agent Plugin and publish it.",
            input_schema=model_input_schema(_CreateSkill, extra_properties=_PLUGIN_ID, extra_required=list(_PLUGIN_ID)),
            required_permissions=_WRITE,
            handler=_create_skill,
            requires_user=True,
            confirmation=_confirm("create", "skill"),
        ),
        BuiltinTool(
            name="plugins__update_skill",
            group=GROUP,
            description=(
                "Change a skill of an Agent Plugin and publish it. Fields left out keep their value; "
                "a list that is given replaces the whole list."
            ),
            input_schema=model_input_schema(_UpdateSkill, extra_properties=_SKILL_ID, extra_required=list(_SKILL_ID)),
            required_permissions=_WRITE,
            handler=_update_skill,
            requires_user=True,
            confirmation=_confirm("update", "skill"),
        ),
        BuiltinTool(
            name="plugins__delete_skill",
            group=GROUP,
            description="Remove a skill and its files from an Agent Plugin and publish it. Past revisions keep it.",
            input_schema=_schema({**_SKILL_ID, "comment": {"type": "string"}}, "comment"),
            required_permissions=_WRITE,
            handler=_delete_skill,
            requires_user=True,
            confirmation=_confirm("delete", "skill"),
        ),
        BuiltinTool(
            name="plugins__render_skill",
            group=GROUP,
            description="Render a skill of an Agent Plugin with the given arguments, to check how it reads.",
            input_schema=_schema({**_SKILL_ID, "arguments": {"type": "object"}}, "arguments"),
            # Shows a skill that is turned off, so rendering alone is not enough.
            required_permissions=[Permission.PLUGINS_READ.value, Permission.SKILLS_RENDER.value],
            handler=_render_skill,
        ),
        BuiltinTool(
            name="plugins__set_skill_enabled",
            group=GROUP,
            description="Turn one skill of an installed Agent Plugin on or off.",
            input_schema=_schema({**_SKILL_ID, "enabled": {"type": "boolean"}}),
            required_permissions=_WRITE,
            handler=_set_skill_enabled,
            requires_user=True,
            confirmation=_confirm("update", "skill"),
        ),
    ],
)
