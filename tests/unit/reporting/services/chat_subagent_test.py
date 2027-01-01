"""Tests for running a task as a separate agent."""

import asyncio
import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage
from mcp.types import Tool

from reporting.authnz import CurrentUser
from reporting.authnz.permissions import ALL_PERMISSIONS
from reporting.schema.report_config import User
from reporting.services import chat_graph, chat_orchestrator, chat_subagent, episodic_memory
from reporting.services.mcp_runtime import ChatActionOutcome, ChatBlockReason

_NOW = "2024-01-01T00:00:00+00:00"
_USER = CurrentUser(
    user=User(user_id="u1", sub="u1", iss="dev", created_at=_NOW, last_login=_NOW),
    jwt_claims={},
    permissions=ALL_PERMISSIONS,
)


def _spec(name: str) -> chat_graph.ChatToolSpec:
    return chat_graph.ChatToolSpec(name=name, kind="tool", description=name, input_schema={"type": "object"})


class _Model:
    """Replays one reply per call and records what it was offered and sent."""

    def __init__(self, *turns: Any) -> None:
        self.turns = list(turns)
        self.offered: list[set[str]] = []
        self.sent: list[str] = []

    def bind_tools(self, tools: Any, **_kwargs: Any) -> "_Model":
        self.offered.append({tool["function"]["name"] for tool in tools})
        return self

    async def astream(self, messages: Any, config: Any = None, **_kwargs: Any) -> Any:
        self.sent.append("\n".join(str(message.content) for message in messages))
        turn = self.turns.pop(0)
        yield AIMessage(content=turn) if isinstance(turn, str) else AIMessage(content="", tool_calls=[turn])


def _call(name: str, /, **args: Any) -> dict[str, Any]:
    return {"name": name, "args": args, "id": f"call-{name}"}


@pytest.fixture
def events(mocker) -> list[Any]:
    seen: list[Any] = []
    mocker.patch.object(chat_subagent, "get_stream_writer", return_value=seen.append)
    return seen


@pytest.fixture(autouse=True)
def _agent(mocker, events) -> Iterator[None]:
    mocker.patch("reporting.settings.CHAT_LLM_PROGRESSIVE_DISCLOSURE", True)
    mocker.patch("reporting.settings.SANDBOX_ENABLED", False)
    chat_graph.set_disclosed_tools({"graph__query"})
    chat_subagent.allow_subagents(
        chat_subagent.SubagentInheritance(
            config={"configurable": {}},
            tool_specs=[_spec(n) for n in ("agent__delegate", "graph__query", "spaces__create", "spaces__delete")],
            tools=[],
            skills=[],
        )
    )
    yield
    chat_subagent.forbid_subagents()
    chat_graph.set_disclosed_tools(())
    episodic_memory.clear_episode_log()


def _use(mocker, model: Any) -> None:
    mocker.patch.object(chat_graph, "get_chat_model", return_value=model)


async def _run(task: str = "count them", context: str = "") -> dict[str, Any]:
    return await chat_subagent.run_subagent(task, context=context, current_user=_USER)


async def test_it_starts_with_what_was_unlocked_but_cannot_delegate(mocker) -> None:
    model = _Model(_call("submit_step_result", result="12 of them"))
    _use(mocker, model)
    out = await _run(context="The label is CVE.")

    assert "graph__query" in model.offered[0]
    assert not {"spaces__create", "spaces__delete", "agent__delegate"} & model.offered[0]
    assert "The label is CVE." in model.sent[0]
    assert out == {"status": "completed", "result": "12 of them"}


async def test_a_sub_agent_cannot_start_another(mocker) -> None:
    inner: list[Any] = []

    async def _tool(_user: Any, name: str, _args: Any, **_kwargs: Any) -> ChatActionOutcome:
        inner.append(await _run("nested"))
        return ChatActionOutcome(text="{}")

    mocker.patch("reporting.services.mcp_runtime.call_tool_for_chat", _tool)
    _use(mocker, _Model(_call("graph__query"), _call("submit_step_result", result="ok")))
    await _run()
    assert "cannot start another" in inner[0]["error"]
    # The agent that started it still can.
    _use(mocker, _Model(_call("submit_step_result", result="again")))
    assert (await _run())["result"] == "again"


async def test_what_it_lacked_is_reported_as_such(mocker) -> None:
    _use(mocker, _Model(_call("submit_step_result", result="Drafted.", missing="a tool that posts to Slack")))
    out = await _run()
    assert out["status"] == "incomplete"
    assert out["missing"] == "a tool that posts to Slack"
    assert "Drafted." in out["result"]


async def test_an_approval_reaches_the_caller_intact_and_in_its_batch(mocker) -> None:
    batches: list[Any] = []

    async def _tool(_user: Any, _name: str, _args: Any, **kwargs: Any) -> ChatActionOutcome:
        batches.append(kwargs.get("confirmation_batch_id"))
        return ChatActionOutcome(
            text='{"confirmation_id": "c1", "status": "pending"}', blocked=ChatBlockReason.CONFIRMATION_REQUIRED
        )

    mocker.patch("reporting.services.mcp_runtime.call_tool_for_chat", _tool)
    _use(mocker, _Model(_call("spaces__create", name="x")))
    chat_subagent.confirmation_batch.set("batch-1")
    chat_graph.set_disclosed_tools({"spaces__create"})
    try:
        out = await _run()
    finally:
        chat_subagent.confirmation_batch.set(None)

    assert out["confirmation_id"] == "c1"
    assert chat_subagent.blocked_reason(json.dumps(out)) is ChatBlockReason.CONFIRMATION_REQUIRED
    assert batches == ["batch-1"]


async def test_a_refused_call_does_not_end_the_task(mocker) -> None:
    async def _tool(*_args: Any, **_kwargs: Any) -> ChatActionOutcome:
        return ChatActionOutcome(text='{"error": "no"}', blocked=ChatBlockReason.PERMISSION_DENIED)

    mocker.patch("reporting.services.mcp_runtime.call_tool_for_chat", _tool)
    _use(mocker, _Model(_call("graph__query"), _call("submit_step_result", result="Found it another way")))
    out = await _run()
    assert out["result"].startswith("Found it another way")
    assert chat_subagent.BLOCKED_KEY not in out


async def test_a_tool_called_before_its_skill_is_loaded_stays_locked(mocker) -> None:
    run = mocker.patch("reporting.services.mcp_runtime.call_tool_for_chat")
    model = _Model(_call("spaces__delete"), _call("submit_step_result", result="ok"))
    _use(mocker, model)
    await _run()
    assert all("spaces__delete" not in offered for offered in model.offered)
    run.assert_not_called()


async def test_it_is_stopped_when_its_time_is_up(mocker) -> None:
    class _Hangs(_Model):
        async def astream(self, *_args: Any, **_kwargs: Any) -> Any:
            await asyncio.sleep(10)
            yield AIMessage(content="late")

    mocker.patch("reporting.settings.CHAT_SUBAGENT_TIMEOUT_SECONDS", 0.05)
    _use(mocker, _Hangs())
    out = await _run()
    assert out["status"] == "incomplete"
    assert "stopped after" in out["error"]


async def test_a_later_agent_is_told_what_an_earlier_one_found(mocker) -> None:
    episodic_memory.start_episode_log()
    _use(mocker, _Model(_call("submit_step_result", result="The label is CVE")))
    await _run("find the label")
    model = _Model(_call("submit_step_result", result="ok"))
    _use(mocker, model)
    await _run("count them")
    assert "The label is CVE" in model.sent[0]


async def test_its_calls_are_shown_under_the_call_that_started_it(mocker, events) -> None:
    async def _tool(*_args: Any, **_kwargs: Any) -> ChatActionOutcome:
        return ChatActionOutcome(text=json.dumps({"data": "y" * 3_000}))

    mocker.patch("reporting.services.mcp_runtime.call_tool_for_chat", _tool)
    _use(mocker, _Model(_call("graph__query"), _call("submit_step_result", result="ok")))
    kept: dict[str, list[dict[str, Any]]] = {}
    tokens = (
        chat_graph._child_detail_event_accumulator.set(kept),
        chat_graph._current_tool_detail_id.set("parent"),
    )
    try:
        await _run()
    finally:
        chat_graph._child_detail_event_accumulator.reset(tokens[0])
        chat_graph._current_tool_detail_id.reset(tokens[1])

    titles = [child["title"] for child in kept["parent"]]
    assert titles.count("Tool: graph__query") == 1
    assert {event["id"] for event in events} == {"parent"}
    assert events[-1]["data"]["title"] == "Tool: agent__delegate"
    live = next(c for c in events[-1]["data"]["children"] if c["title"] == "Tool: graph__query")
    assert len(live["body"]) <= 600


async def test_an_ordinary_result_is_not_a_block() -> None:
    assert chat_subagent.blocked_reason('{"status": "completed"}') is None
    assert chat_subagent.blocked_reason("not json") is None
    assert chat_orchestrator._UNAVAILABLE_BLOCKS.isdisjoint(chat_subagent._USER_BLOCKS)


async def test_a_plan_step_is_not_offered_delegation(mocker) -> None:
    tools = [Tool(name=name, input_schema={"type": "object"}) for name in ("agent__delegate", "graph__query")]
    mocker.patch.object(chat_orchestrator, "_list_chat_tools", AsyncMock(return_value=tools))
    mocker.patch.object(chat_orchestrator, "_list_chat_prompts", AsyncMock(return_value=[]))
    specs = (await chat_orchestrator._worker_tool_specs(_USER))[0]
    assert [spec.name for spec in specs] == ["graph__query"]
