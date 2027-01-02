"""Tests for the ``agent`` MCP built-ins."""

from unittest.mock import AsyncMock

from reporting.services import chat_subagent
from reporting.services.mcp_builtins import agent, always_disclosed_tool_names, list_builtin_tools


async def test_delegating_needs_a_task(mocker) -> None:
    run = mocker.patch.object(chat_subagent, "run_subagent", AsyncMock())
    assert "error" in await agent._handle_delegate({"task": " "}, None)
    run.assert_not_awaited()


async def test_delegation_is_chat_only() -> None:
    assert agent.DELEGATE_TOOL not in {tool.name for tool in list_builtin_tools()}
    assert agent.DELEGATE_TOOL in {tool.name for tool in list_builtin_tools(include_chat_only=True)}
    assert agent.DELEGATE_TOOL in always_disclosed_tool_names()


async def test_core_tools_are_always_disclosed(mocker) -> None:
    mocker.patch("reporting.settings.CHAT_CORE_TOOLS", ("graph__query",))
    assert "graph__query" in always_disclosed_tool_names()
