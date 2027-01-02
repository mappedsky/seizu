"""Run one task as a separate chat agent, on behalf of the agent that asked.

A sub-agent is a plan step without a plan: the same loop
(:func:`chat_orchestrator._run_worker_step`), so it has the same skills, tools,
sandbox, approvals and budget rules as every other agent. What this module adds
is the hand-over on either side: what the agent starts with, and what its caller
is told when it ends.

Only the agent answering the user may start one. It publishes what a sub-agent
inherits with :func:`allow_subagents`; a plan step and a sub-agent clear it, and
are never offered the tool (AGT-068).
"""

import asyncio
import json
import logging
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer

from reporting import settings
from reporting.authnz import CurrentUser
from reporting.services import chat_budget, episodic_memory, sandbox_session
from reporting.services.mcp_builtins.agent import DELEGATE_TOOL
from reporting.services.mcp_runtime import ChatBlockReason

if TYPE_CHECKING:
    from mcp.types import Prompt, Tool

    from reporting.services.chat_graph import ChatToolSpec

logger = logging.getLogger(__name__)

#: Top-level key of a result whose agent stopped for the user, holding the
#: block reason. The rest of that result is the blocked call's own payload.
BLOCKED_KEY = "subagent_blocked"

#: Appended to ``worker:<id>`` to name a sub-agent's model calls in the ledger.
BUDGET_PHASE = "sandbox_subagent"

#: Blocks only the user can clear, so the caller's turn has to stop for them too.
_USER_BLOCKS = frozenset(
    {
        ChatBlockReason.CONFIRMATION_REQUIRED,
        ChatBlockReason.INPUT_REQUIRED,
        ChatBlockReason.AUTHENTICATION_REQUIRED,
        ChatBlockReason.CONFIRMATION_DENIAL_LIMIT,
    }
)

_CONTEXT_MAX_CHARS = 60_000
_ESTIMATED_TOKENS = 64_000
_LIVE_BODY_CHARS = 600


@dataclass
class SubagentInheritance:
    """What the agent answering the user passes on to the ones it starts."""

    config: RunnableConfig
    tool_specs: "list[ChatToolSpec]"
    tools: "list[Tool]"
    skills: "list[Prompt]"
    started: int = field(default=0)


_inheritance: ContextVar[SubagentInheritance | None] = ContextVar("_subagent_inheritance", default=None)
#: Approval batch of the reply that started this agent, so that approvals raised
#: by agents started together are decided, and resumed, together.
confirmation_batch: ContextVar[str | None] = ContextVar("_subagent_confirmation_batch", default=None)


def allow_subagents(inheritance: SubagentInheritance) -> None:
    _inheritance.set(inheritance)


def forbid_subagents() -> None:
    _inheritance.set(None)


class _ChildDetails:
    """Files a sub-agent's detail events under the call that started it.

    ``children`` is what is kept with the message, in full. Every live frame
    repeats the whole list, so a frame carries only the start of each body, and
    thinking is sent once it is finished rather than as it grows.
    """

    def __init__(self, writer: Any, parent_id: str | None, children: list[dict[str, Any]]) -> None:
        self._writer = writer
        self._parent_id = parent_id
        self._children = children

    def __call__(self, chunk: Any) -> None:
        data = chunk.get("data") if isinstance(chunk, dict) and chunk.get("kind") == "detail" else None
        if not isinstance(data, dict) or data.get("kind") == "step":
            return
        if data.get("kind") == "thinking" and data.get("status") == "running":
            return
        child = {key: value for key, value in data.items() if key != "step_id"}
        child.setdefault("detail_id", chunk.get("id"))
        for index, known in enumerate(self._children):
            if known.get("detail_id") == child["detail_id"]:
                self._children[index] = child
                break
        else:
            self._children.append(child)
        if self._parent_id is None:
            return
        frame = {
            "kind": "subagent",
            "title": f"Tool: {DELEGATE_TOOL}",
            "status": "running",
            "detail_id": self._parent_id,
            "children": [{**item, "body": str(item.get("body") or "")[:_LIVE_BODY_CHARS]} for item in self._children],
        }
        self._writer({"kind": "detail", "id": self._parent_id, "data": frame})


async def run_subagent(task: str, *, context: str, current_user: CurrentUser | None) -> dict[str, Any]:
    """Run ``task`` as its own agent and return what its caller is told."""
    # Imported here: both import the built-in registry this is reached through.
    from reporting.services import chat_graph, chat_orchestrator

    inherited = _inheritance.get()
    if inherited is None:
        return {"error": "This agent cannot start another one. Do the work yourself with the tools you have."}
    try:
        writer: Any = get_stream_writer()
    except RuntimeError:
        writer = lambda _: None  # noqa: E731
    parent_id = chat_graph._current_tool_detail_id.get()
    accumulator = chat_graph._child_detail_event_accumulator.get()
    children: list[dict[str, Any]] = (
        accumulator.setdefault(parent_id, []) if accumulator is not None and parent_id else []
    )
    # Taken before the agent starts, since it begins a log of its own.
    episode_log = episodic_memory.current_episode_log()
    session = sandbox_session.current_sandbox_session()
    recall = ""
    if episode_log is not None:
        recall = episode_log.recall(sandbox_id=session.expected_sandbox_id if session is not None else "")

    specs = [spec for spec in inherited.tool_specs if spec.name != DELEGATE_TOOL]
    step_id = f"agent-{uuid.uuid4().hex[:8]}"
    step: dict[str, Any] = {
        "id": step_id,
        "goal": task,
        "handed_over": context[:_CONTEXT_MAX_CHARS],
        # What this turn's other agents found, and the files they left.
        "recall": recall,
        "action_kind": "auto",
        "depends_on": [],
        "status": "ran",
        "estimated_tokens": _ESTIMATED_TOKENS,
    }
    # The caller still has to answer, so an agent gets a share of what is left
    # and never all of it, by the same arithmetic as a plan with one step to go.
    schedule = [step, {"id": "answer", "goal": "Answer the user", "depends_on": [step_id], "status": "pending"}]
    controller = chat_budget.budget_controller_from_config(inherited.config)
    inherited.started += 1
    if controller is not None:
        controller.set_planned_steps(1 + inherited.started)

    try:
        # A task of its own, so that what the agent sets for itself (its Python
        # variables, its episode log, not delegating) never reaches the caller.
        run = asyncio.create_task(
            chat_orchestrator._run_worker_step_with_session(
                step,
                plan=schedule,
                results=[],
                model=chat_graph.get_chat_model("sandbox_subagent"),
                summary_model=chat_graph.get_chat_model("worker_summary"),
                current_user=current_user,
                session_key=chat_graph._client_thread_id_from_config(inherited.config),
                config=inherited.config,
                tool_specs=specs,
                disclosed_names=set(chat_graph.current_disclosed_tools()),
                writer=_ChildDetails(writer, parent_id, children),
                skill_tools=inherited.tools,
                skill_prompts=inherited.skills,
                phase_suffix=f":{BUDGET_PHASE}",
                confirmation_batch_id=confirmation_batch.get(),
            )
        )
        result = await asyncio.wait_for(run, timeout=settings.CHAT_SUBAGENT_TIMEOUT_SECONDS)
    except TimeoutError:
        return {
            "status": "incomplete",
            "error": (
                f"The agent was stopped after {settings.CHAT_SUBAGENT_TIMEOUT_SECONDS} seconds without a result. "
                "Files it saved are still in the sandbox. Do not hand over the same task again; make it smaller."
            ),
        }
    outcome = _outcome(result)
    if episode_log is not None and outcome.get("result") and BLOCKED_KEY not in outcome:
        # Only what it found: a failure recorded as ground covered would keep
        # later agents from trying.
        episode_log.append(task, str(outcome["result"]))
    return outcome


def _outcome(result: dict[str, Any]) -> dict[str, Any]:
    """What the caller is told, from the finished step's result."""
    output = str(result.get("output") or "").strip()
    blocked = result.get("blocked")
    if blocked and ChatBlockReason(blocked) in _USER_BLOCKS:
        try:
            payload = json.loads(result.get("blocked_content") or "{}")
        except ValueError:
            payload = {}
        return {**(payload if isinstance(payload, dict) else {}), BLOCKED_KEY: blocked}
    missing = str(result.get("missing") or "")
    unfinished = missing or any(
        result.get(key) for key in ("execution_error", "budget_exhausted", "budget_capped", "stuck")
    )
    outcome: dict[str, Any] = {
        "status": "incomplete" if unfinished or not output else "completed",
        "result": output or str(result.get("execution_error") or "The agent returned nothing."),
    }
    if missing:
        outcome["missing"] = missing
        outcome["note"] = "The agent could not get what `missing` names. Handing the task over again will not help."
    elif result.get("budget_exhausted") or result.get("budget_capped"):
        outcome["note"] = "The agent used up its budget. Work from what it found rather than starting it again."
    return outcome


def blocked_reason(content: str) -> ChatBlockReason | None:
    """Why a sub-agent stopped for the user, read from its tool result."""
    try:
        data = json.loads(content)
        return ChatBlockReason(data[BLOCKED_KEY])
    except (ValueError, KeyError, TypeError):
        return None
