from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from reporting.authnz import CurrentUser
from reporting.routes.chat import _to_history_message
from reporting.schema.chat import ChatStepThinking
from reporting.schema.report_config import User
from reporting.services import chat_graph, chat_orchestrator, chat_step_thinking, report_store
from reporting.services.chat_step_thinking import StepThinkingRecorder


def _config(turn_id: str = "turn-1") -> Any:
    user = User(
        user_id="user-1",
        sub="sub",
        iss="iss",
        email="user@example.com",
        created_at="2024-01-01T00:00:00+00:00",
        last_login="2024-01-01T00:00:00+00:00",
    )
    current = CurrentUser(user=user, jwt_claims={}, permissions=frozenset())
    return chat_graph.build_turn_config(current, "thread-1", budget_controller=None, turn_id=turn_id)


def _frame(body: str, *, detail_id: str = "d1", phase: str = "worker:s1", status: str = "completed") -> dict[str, Any]:
    return {
        "kind": "detail",
        "id": detail_id,
        "data": chat_graph._reasoning_detail_data(detail_id, phase, body, status=status),
    }


@pytest.fixture
def save(mocker):
    return mocker.patch.object(report_store, "save_chat_step_thinking", AsyncMock())


async def test_recorder_passes_everything_on_and_keeps_only_thinking(save):
    seen: list[Any] = []
    recorder = StepThinkingRecorder(seen.append)
    frames = [
        _frame("first", status="running"),
        _frame("first and last"),
        _frame("cut off", detail_id="d2", status="running"),
        _frame("about the plan", detail_id="d3", phase="planner"),
        {"kind": "detail", "id": "t1", "data": {"kind": "tool", "title": "Tool: x", "step_id": "s1"}},
        {"kind": "token", "content": "hi"},
    ]
    for frame in frames:
        recorder(frame)
    await recorder.save(_config())
    await recorder.save(_config())

    assert seen == frames
    save.assert_awaited_once()
    user_id, thread_id, run_id, entries = save.await_args.args
    assert (user_id, thread_id, run_id) == ("user-1", "thread-1", "turn-1")
    assert [(entry.detail_id, entry.step_id, entry.body) for entry in entries] == [
        ("d1", "s1", "first and last"),
        ("d2", "s1", "cut off"),
        ("d3", "", "about the plan"),
    ]


async def test_a_failed_save_does_not_fail_the_step(save):
    save.side_effect = RuntimeError("down")
    recorder = StepThinkingRecorder(None)
    recorder(_frame("x"))
    await recorder.save(_config())


async def test_headless_runs_are_filed_under_an_id_of_their_own():
    first, second = (chat_step_thinking.message_metadata(_config("")) for _ in range(2))
    assert first["seizu_thinking_runs"][0].startswith("run_")
    assert first != second


@pytest.mark.parametrize("fails", [False, True])
async def test_a_step_saves_its_thinking_however_it_ends(mocker, save, fails):
    async def run(step: dict[str, Any], *, writer: Any, **_kwargs: Any) -> dict[str, Any]:
        writer(_frame("why"))
        if fails:
            raise RuntimeError("broken")
        return {"step_id": step["id"], "output": "done"}

    mocker.patch.object(chat_orchestrator, "_run_worker_step", run)
    mocker.patch.object(chat_orchestrator.sandbox_tools, "release_agent_scope", AsyncMock())
    call = chat_orchestrator._run_worker_step_with_session({"id": "s1"}, writer=lambda _: None, config=_config())
    if fails:
        with pytest.raises(RuntimeError):
            await call
    else:
        # Nothing extra is returned, since a result goes through Temporal.
        assert await call == {"step_id": "s1", "output": "done"}

    assert [entry.body for entry in save.await_args.args[3]] == ["why"]


async def test_a_subagents_thinking_is_left_to_its_call(mocker, save):
    async def run(step: dict[str, Any], *, writer: Any, **_kwargs: Any) -> dict[str, Any]:
        writer(_frame("why"))
        return {}

    mocker.patch.object(chat_orchestrator, "_run_worker_step", run)
    mocker.patch.object(chat_orchestrator.sandbox_tools, "release_agent_scope", AsyncMock())
    await chat_orchestrator._run_worker_step_with_session(
        {"id": "s1"}, writer=lambda _: None, config=_config(), phase_suffix=":sandbox_subagent"
    )
    save.assert_not_awaited()


async def test_the_check_of_a_step_saves_its_thinking(mocker, save):
    async def verify(_step: Any, _result: Any, _config: Any, writer: Any) -> tuple[bool, str]:
        writer(_frame("looks right", phase="verifier:s1"))
        return True, "ok"

    mocker.patch.object(chat_orchestrator, "_verify_step", verify)
    mocker.patch.object(chat_orchestrator, "get_stream_writer", return_value=lambda _: None)
    state: Any = {
        "messages": [],
        "plan": [{"id": "s1", "goal": "g", "status": "ran", "depends_on": []}],
        "step_results": [{"step_id": "s1"}],
    }
    await chat_orchestrator.verifier_node(state, _config())

    assert [(entry.step_id, entry.body) for entry in save.await_args.args[3]] == [("s1", "looks right")]


@pytest.mark.parametrize("fails", [False, True])
async def test_planning_saves_its_thinking(mocker, save, fails):
    async def plan(_messages: Any, _config: Any, writer: Any) -> Any:
        writer(_frame("two parts", phase="planner"))
        if fails:
            raise ValueError("no JSON")
        return chat_orchestrator._Plan(steps=[])

    mocker.patch.object(chat_orchestrator, "_invoke_planner", plan)
    mocker.patch.object(chat_orchestrator, "_list_chat_prompts", AsyncMock(return_value=[]))
    mocker.patch.object(chat_orchestrator, "_list_chat_tools", AsyncMock(return_value=[]))
    mocker.patch.object(chat_orchestrator, "get_stream_writer", return_value=lambda _: None)
    await chat_orchestrator.planner_node({"messages": [HumanMessage(content="go")]}, _config())

    assert [(entry.step_id, entry.body) for entry in save.await_args.args[3]] == [("", "two parts")]


async def test_replanning_saves_the_thinking_of_both_attempts(mocker, save):
    step = chat_orchestrator._PlannedStep(id="s1", goal="g", success_criteria="c")
    attempts = iter([step.model_copy(update={"depends_on": ["nowhere"]}), step])
    live: list[Any] = []

    async def plan(_messages: Any, _config: Any, writer: Any) -> Any:
        planned = next(attempts)
        writer(_frame(f"waits for {planned.depends_on}", detail_id=str(planned.depends_on), phase="planner"))
        return chat_orchestrator._Plan(steps=[planned])

    mocker.patch.object(chat_orchestrator, "_invoke_planner", plan)
    mocker.patch.object(chat_orchestrator, "_list_chat_prompts", AsyncMock(return_value=[]))
    mocker.patch.object(chat_orchestrator, "_list_chat_tools", AsyncMock(return_value=[]))
    mocker.patch.object(chat_orchestrator, "get_stream_writer", return_value=live.append)
    await chat_orchestrator.planner_node({"messages": [HumanMessage(content="go")]}, _config())

    thoughts = ["waits for ['nowhere']", "waits for []"]
    save.assert_awaited_once()
    assert [entry.body for entry in save.await_args.args[3]] == thoughts
    assert [frame["data"]["body"] for frame in live if frame["data"]["kind"] == "thinking"] == thoughts


async def test_splitting_a_step_saves_its_thinking(mocker, save):
    async def expand(_plan: Any, _results: Any, _config: Any, writer: Any) -> list[str]:
        writer(_frame("one per item", phase="planner:s2"))
        raise RuntimeError("out of budget")

    mocker.patch.object(chat_orchestrator, "_expand_mapped_steps", expand)
    mocker.patch.object(chat_orchestrator, "get_stream_writer", return_value=lambda _: None)
    state: Any = {
        "messages": [HumanMessage(content="go")],
        "plan": [{"id": "s2", "goal": "g", "status": "pending", "depends_on": []}],
        "step_results": [],
    }
    with pytest.raises(RuntimeError, match="out of budget"):
        await chat_orchestrator.dispatcher_node(state, _config())

    assert [(entry.step_id, entry.body) for entry in save.await_args.args[3]] == [("s2", "one per item")]


async def test_a_paused_plan_names_its_run(mocker):
    mocker.patch.object(chat_orchestrator, "get_stream_writer", return_value=lambda _: None)
    state: Any = {"messages": [HumanMessage(content="go")], "plan": [], "step_results": []}
    update = await chat_orchestrator.confirmation_pause_node(state, _config())
    assert update["messages"][-1].response_metadata["seizu_thinking_runs"] == ["turn-1"]


def _messages() -> list[Any]:
    step = {"kind": "step", "title": "Step: g", "status": "completed", "step_id": "s1"}
    answer = AIMessage(
        content="partial", id="m2", response_metadata={"seizu_details": [step], "seizu_thinking_runs": ["turn-1"]}
    )
    more = AIMessage(content="rest", id="m3", response_metadata={"seizu_thinking_runs": ["turn-2"]})
    return [
        HumanMessage(content="q", id="m1"),
        chat_graph._merge_ai_continuation(answer, more),
        AIMessage(content="direct", id="m4"),
    ]


async def test_history_files_thinking_under_the_message_and_step(mocker):
    listed = mocker.patch.object(
        report_store,
        "list_chat_step_thinking",
        AsyncMock(
            return_value={
                run: [ChatStepThinking(step_id=step_id, detail_id=f"d-{run}", title="Thinking", body=run)]
                for run, step_id in (("turn-1", ""), ("turn-2", "s1"))
            }
        ),
    )
    messages = _messages()
    history = [item for index, raw in enumerate(messages) if (item := _to_history_message(raw, index))]
    await chat_step_thinking.add_to_history("owner", "thread-1", messages, history)

    listed.assert_awaited_once_with("owner", "thread-1", ["turn-1", "turn-2"])
    details: Any = (history[1].metadata or {})["details"]
    assert [(d["kind"], d.get("step_id"), d.get("body")) for d in details] == [
        ("thinking", None, "turn-1"),
        ("thinking", "s1", "turn-2"),
        ("step", "s1", None),
    ]
    assert "details" not in (history[0].metadata or {})
    assert "details" not in (history[2].metadata or {})


async def test_history_survives_a_store_that_cannot_answer(mocker):
    mocker.patch.object(report_store, "list_chat_step_thinking", AsyncMock(side_effect=RuntimeError("down")))
    messages = _messages()
    history = [item for index, raw in enumerate(messages) if (item := _to_history_message(raw, index))]
    await chat_step_thinking.add_to_history("owner", "thread-1", messages, history)
    assert len((history[1].metadata or {})["details"]) == 1  # type: ignore[arg-type]
