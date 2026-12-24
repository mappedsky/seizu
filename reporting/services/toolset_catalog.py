"""One read view over built-in, external MCP and user-defined toolsets.

Shared by the REST routes and the ``toolsets__*`` MCP tools so both describe the
same catalog (AGT-064). Reading it never makes a tool callable: built-in and
external entries are synthetic and read-only, and calls are authorized where
they are made.
"""

from reporting.authnz import CurrentUser
from reporting.schema.mcp_config import ToolItem, ToolsetListItem
from reporting.services import external_mcp, report_store
from reporting.services.mcp_builtins.synthetic import (
    builtin_tool,
    builtin_tools_for_group,
    builtin_toolset,
    builtin_toolsets,
    group_name_from_toolset_id,
    is_builtin_toolset_id,
)


def read_only_reason(toolset_id: str) -> str | None:
    """Why a toolset can't be modified, or None when it is not synthetic."""
    if is_builtin_toolset_id(toolset_id):
        return "Built-in toolsets are read-only"
    if external_mcp.parse_external_toolset_id(toolset_id) is not None:
        return "External MCP toolsets are read-only"
    return None


def with_effective_tool_state(tool: ToolItem, toolset: ToolsetListItem) -> ToolItem:
    """Return a tool with parent-disabled state folded in."""
    disabled_reason = None
    if not toolset.enabled:
        disabled_reason = "toolset_disabled"
    elif not tool.enabled:
        disabled_reason = "tool_disabled"
    return tool.model_copy(
        update={
            "effective_enabled": tool.enabled and toolset.enabled,
            "disabled_reason": disabled_reason,
        }
    )


async def list_toolsets() -> list[ToolsetListItem]:
    """Every toolset. External proxies come from configuration, not discovery."""
    return builtin_toolsets() + external_mcp.external_toolsets() + await report_store.list_toolsets()


async def get_toolset(toolset_id: str) -> ToolsetListItem | None:
    if external_mcp.parse_external_toolset_id(toolset_id) is not None:
        return next((item for item in external_mcp.external_toolsets() if item.toolset_id == toolset_id), None)
    group = group_name_from_toolset_id(toolset_id)
    if group is not None:
        return builtin_toolset(group)
    return await report_store.get_toolset(toolset_id)


async def list_tools(
    toolset_id: str, current_user: CurrentUser, *, raise_authentication: bool = False
) -> list[ToolItem] | None:
    """A toolset's tools, or None when there is no such toolset.

    An external toolset is discovered as ``current_user``. If that user has not
    authorized the proxy, the result is one placeholder entry saying so, or
    ``ExternalMCPAuthenticationRequired`` with ``raise_authentication``. Any
    other discovery failure raises.
    """
    proxy = external_mcp.parse_external_toolset_id(toolset_id)
    if proxy is not None:
        if raise_authentication:
            tools = await external_mcp.discover_proxy_tools(proxy, current_user)
            return [external_mcp.external_tool_to_item(proxy, tool) for tool in tools]
        return await external_mcp.list_tool_items_for_proxy(proxy, current_user)
    group = group_name_from_toolset_id(toolset_id)
    if group is not None:
        return builtin_tools_for_group(group) if builtin_toolset(group) is not None else None
    toolset = await report_store.get_toolset(toolset_id)
    if toolset is None:
        return None
    return [with_effective_tool_state(tool, toolset) for tool in await report_store.list_tools(toolset_id)]


async def get_tool(
    toolset_id: str, tool_id: str, current_user: CurrentUser, *, raise_authentication: bool = False
) -> ToolItem | None:
    """One tool, or None when it does not exist in that toolset."""
    if external_mcp.parse_external_toolset_id(toolset_id) is not None:
        tools = await list_tools(toolset_id, current_user, raise_authentication=raise_authentication)
        return next((tool for tool in tools or [] if tool.tool_id == tool_id), None)
    if is_builtin_toolset_id(toolset_id):
        synthetic = builtin_tool(tool_id)
        return synthetic if synthetic is not None and synthetic.toolset_id == toolset_id else None
    tool = await report_store.get_tool(tool_id)
    if tool is None or tool.toolset_id != toolset_id:
        return None
    toolset = await report_store.get_toolset(toolset_id)
    return with_effective_tool_state(tool, toolset) if toolset is not None else None
