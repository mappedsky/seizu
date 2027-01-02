import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Annotated, Any, Literal, NotRequired, Protocol, cast

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from mcp.types import Prompt, Tool, ToolAnnotations
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel
from typing_extensions import TypedDict

from reporting import settings
from reporting.authnz import CurrentUser
from reporting.authnz.permissions import Permission
from reporting.schema.chat import THINKING_ELISION
from reporting.schema.confirmations import ActionConfirmation
from reporting.schema.mcp_config import SKILL_INPUTS_HEADING
from reporting.services import (
    action_confirmations,
    chat_budget,
    chat_context,
    chat_models,
    chat_step_thinking,
    chat_subagent,
    episodic_memory,
    external_mcp,
    mcp_builtins,
    mcp_runtime,
    model_profiles,
    report_store,
    sandbox_session,
    telemetry,
)
from reporting.services.chat_budget import (
    BudgetExceeded,
    budget_controller_from_config,
    estimate_tokens,
    usage_cost_usd,
    usage_from_message,
)
from reporting.services.chat_messages import (
    CONTINUATION_MARKDOC,
    MessageTag,
    drop_tagged,
    has_tag,
    message_text,
    stamp_created_at,
    strip_chat_ui_markers,
    tag_message,
)
from reporting.services.mcp_builtins import sandbox as sandbox_tools
from reporting.services.mcp_builtins.agent import DELEGATE_TOOL
from reporting.services.mcp_runtime import ChatBlockReason
from reporting.services.untrusted import fenced_within
from reporting.utils.sql import build_database_url

logger = logging.getLogger(__name__)

# Holds the outer detail event ID for the currently-executing tool call so that
# a subagent tool handler (agent__delegate) can address the same detail
# entry the outer loop pre-emitted and grow its nested children list in place.
# Set inside _run_tool_call_batch.run_one before calling the handler; each
# asyncio.gather task gets its own context copy so parallel calls don't interfere.
_current_tool_detail_id: ContextVar[str | None] = ContextVar("_current_tool_detail_id", default=None)

# Collects the nested child details produced by a subagent tool handler, keyed by
# the outer tool call's detail id.  A handler (e.g. sandbox) appends/updates its
# inner-tool detail dicts in the list for its own detail id; the outer loop reads
# them back to attach a ``children`` array to that tool's final/persisted detail,
# so the whole subagent run is one entry that survives a page reload.  Set to a
# fresh dict before each _run_tool_call_batch call; asyncio tasks inherit the same
# dict reference, so parallel calls share it safely (each writes a distinct key).
_child_detail_event_accumulator: ContextVar[dict[str, list[dict[str, Any]]] | None] = ContextVar(
    "_child_detail_event_accumulator", default=None
)

# The running agent's currently-disclosed tool names, for agent__delegate: a
# sub-agent starts with what its caller has unlocked. Ambient because a handler
# is reached through the MCP runtime, which passes only (args, current_user).
# Set per turn and per worker step; an asyncio.gather task inherits its step's.
_current_disclosed_tools: ContextVar[frozenset[str]] = ContextVar("_current_disclosed_tools", default=frozenset())


def set_disclosed_tools(names: Iterable[str]) -> None:
    _current_disclosed_tools.set(frozenset(names))


def current_disclosed_tools() -> frozenset[str]:
    return _current_disclosed_tools.get()


def add_timestamped_messages(left: Any, right: Any) -> Any:
    """``add_messages``, stamping each newly-arriving message with its time.

    One choke point rather than every ``HumanMessage``/``AIMessage`` construction
    site: the route, the agent nodes, the orchestrator and headless runs all reach
    the checkpoint through this reducer, so none of them can forget.

    Only messages whose id is not already in the state are stamped. Nodes routinely
    return the whole list (``[*trimmed, ai_message]``), and messages persisted
    before timestamps existed must stay untimed rather than be back-dated to now.
    """
    known_ids = {getattr(message, "id", None) for message in left} if isinstance(left, list) else set()
    for message in right if isinstance(right, list) else [right]:
        if isinstance(message, (HumanMessage, AIMessage)) and getattr(message, "id", None) not in known_ids:
            stamp_created_at(message)
    return add_messages(left, right)


class ChatState(TypedDict):
    messages: Annotated[list[Any], add_timestamped_messages]
    # Orchestration state (plan -> dispatch -> verify). All optional so the
    # simple single-agent path never has to populate them; they round-trip
    # through the checkpointer so an orchestrated turn can resume mid-plan.
    # Each uses the default overwrite reducer: the dispatcher is the sole writer
    # of ``plan``/``step_results`` per super-step (worker parallelism happens
    # inside the node via asyncio), so no concurrent-write reducer is needed.
    route: NotRequired[str]  # "simple" | "orchestrate"
    plan: NotRequired[list[dict[str, Any]]]  # serialized PlanStep dicts
    step_results: NotRequired[list[dict[str, Any]]]  # per-step worker outputs
    missing_abilities: NotRequired[list[str]]  # what the request needs and no skill or tool provides
    iteration: NotRequired[int]  # verify-driven retry cycles consumed
    budget: NotRequired[dict[str, Any]]  # serializable per-turn run budget ledger
    run_errors: NotRequired[list[str]]  # non-fatal orchestration/runtime diagnostics
    # The conversation's sandbox, suspended between turns and resumed by this id
    # on the next one, and the ledger of what its turns have already gathered
    # (including the files sitting in that sandbox). Both are per-thread and
    # overwrite-reduced: whichever node ran the turn's delegations is the sole
    # writer. See reporting.services.episodic_memory.
    sandbox_id: NotRequired[str]
    session_memory: NotRequired[dict[str, Any]]
    # Oldest history, condensed, so a long conversation stays inside the model's
    # window without silently losing what it said. See _compact_history.
    history_summary: NotRequired[dict[str, Any]]
    # Tool names the conversation has already unlocked under progressive
    # disclosure. ``disclosed_tool_names`` is otherwise a per-turn local, so a
    # turn that ended mid-flow (rate limit, output cap) would lose the tools a
    # rendered skill had surfaced; persisting the set here lets the next turn
    # call them without re-rendering the disclosing skill. Overwrite reducer:
    # ``chat_agent_node`` is the sole writer and writes back the full union.
    disclosed_tools: NotRequired[list[str]]


class ChatGraph(Protocol):
    """The two methods Seizu calls on a compiled graph.

    ``config`` and ``stream_mode`` are deliberately untyped: this Protocol
    exists so the module does not depend on LangGraph's own generics, and the
    concrete signatures are narrower than a caller here needs to know
    (``stream_mode`` is a Literal union, ``config`` a TypedDict).
    """

    def astream(
        self,
        input: ChatState,
        config: Any,
        *,
        stream_mode: Any,
    ) -> Any: ...

    def aget_state(self, config: Any) -> Any: ...


class ChatModel(Protocol):
    def astream(
        self,
        input: list[BaseMessage],
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[Any]: ...


_chat_graph: ChatGraph | None = None
# What the pool actually yields: it is constructed with
# ``row_factory=dict_row``, which typing cannot see. psycopg types a pool by
# its connection class, and a parameterized one must not be passed --
# psycopg_pool substitutes its own ``AsyncPoolConnection`` only when
# ``connection_class is AsyncConnection``.
type _DictRowPool = AsyncConnectionPool[AsyncConnection[dict[str, Any]]]

_chat_checkpoint_pool: _DictRowPool | None = None


@dataclass(frozen=True)
class ChatToolSpec:
    name: str
    kind: Literal["skill", "tool"]
    description: str
    input_schema: dict[str, Any]
    llm_name: str | None = None
    annotations: ToolAnnotations | None = None
    skill_id: str = ""
    skill_name: str = ""
    skill_version: int = 0


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any]
    spec: ChatToolSpec


@dataclass(frozen=True)
class ToolCallResult:
    request: ToolCallRequest
    content: str
    blocked: ChatBlockReason | None = None
    tools_required: tuple[str, ...] = ()


@dataclass(frozen=True)
class LLMTurnResult:
    message: AIMessage
    streamed: str
    # Normalized: reads "length" whenever the turn was cut off by the output cap,
    # including when the provider claimed otherwise. See _effective_finish_reason.
    finish_reason: str | None = None
    # Exactly what the provider reported, kept for diagnosis when the two differ.
    provider_finish_reason: str | None = None
    details: tuple[dict[str, Any], ...] = ()
    # True when the model emitted raw tool-call protocol markup as text instead
    # of a structured tool call (seen with some DeepSeek models). The markup is
    # withheld from the user; the caller retries the turn once, then degrades.
    tool_markup_leaked: bool = False
    # Best-effort tool names parsed out of that leaked markup, so the retry can
    # tell the model specifically which tool it reached for and how to unlock it.
    leaked_tool_names: tuple[str, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    # Part of output_tokens: what the model spent thinking (AGT-033).
    reasoning_tokens: int = 0
    # The thinking itself, bounded. Diagnosis only; never replayed as context --
    # _strip_reasoning_context governs what a model is shown again.
    reasoning_text: str = ""
    cost_usd: float = 0.0
    usage_estimated: bool = False
    # What the provider served from its prompt cache. Carried so the span can
    # report whether the cache was hit.
    cache_read_tokens: int = 0


@dataclass(frozen=True)
class AnswerBudget:
    min_words: int
    max_words: int
    max_bullets: int
    max_tables: int


# Provider sentinel. "mock" keeps chat deterministic and keyless; every other
# value routes through LiteLLM, so the supported provider/model surface is
# whatever LiteLLM supports rather than a fixed in-code allowlist. LiteLLM owns
# the cross-provider quirks (base_url/api_key handling, DeepSeek-shape endpoints,
# reasoning_content normalization) that Seizu used to special-case here.
_MOCK_PROVIDER = "mock"


@dataclass(frozen=True)
class TerminalTool:
    """A synthetic tool whose call ends an agent loop and carries its result.

    Both loops finish on this explicit call rather than on the model going quiet.
    Absence of a tool call is ambiguous — the model may be about to continue, or
    may have called a tool that does not exist, which ``_tool_call_requests``
    drops silently — and reading that as completion is how a turn ends with a
    preamble in place of its answer. The loops intercept the call by name and
    never dispatch it to MCP.

    Instances differ only in wording and in *when* they are offered, so the spec,
    the argument extraction and the partition live here once.
    """

    name: str
    argument: str
    description: str
    argument_description: str
    # Further string arguments the call may carry, as name -> description.
    optional: dict[str, str] = field(default_factory=dict)

    @property
    def spec(self) -> "ChatToolSpec":
        return ChatToolSpec(
            name=self.name,
            kind="tool",
            description=self.description,
            input_schema={
                "type": "object",
                "properties": {
                    name: {"type": "string", "description": text}
                    for name, text in {self.argument: self.argument_description, **self.optional}.items()
                },
                "required": [self.argument],
            },
        )

    def result_text(self, request: "ToolCallRequest", argument: str = "") -> str:
        value = request.arguments.get(argument or self.argument)
        return value.strip() if isinstance(value, str) else ""

    def partition(self, requests: list["ToolCallRequest"]) -> tuple["ToolCallRequest | None", list["ToolCallRequest"]]:
        """Split a turn's calls into (this tool's call if any, everything else)."""
        terminal = next((request for request in requests if request.name == self.name), None)
        return terminal, [request for request in requests if request.name != self.name]


# Exposed post-action only, so trivial pre-action replies keep streaming directly
# instead of arriving as one tool-argument blob.
FINAL_ANSWER_TOOL = TerminalTool(
    name="respond_to_user",
    argument="answer",
    description=(
        "Deliver your complete final answer to the user and end the turn. Call this once you have enough "
        "information from the tools/skills you already ran. Put the full user-facing answer in `answer`; do "
        "not call any other tool in the same step. If you still need live data, call that tool instead."
    ),
    argument_description="The complete, user-facing final answer for this turn.",
)

# The orchestrator's per-step equivalent. Offered on every worker turn, not just
# post-action: a worker's output is consumed by code rather than streamed, so
# there is no fast path that plain text should be allowed to take.
STEP_RESULT_TOOL = TerminalTool(
    name="submit_step_result",
    argument="result",
    description=(
        "Finish this step. Call this exactly once, when you have everything the step needs, passing the "
        "complete factual result. This call is the only way to end the step."
    ),
    argument_description=(
        "The complete factual result for this step: the concrete findings and values produced, plus any part "
        "of the goal that could not be completed. This text is all that survives the step, so never pass a "
        "preamble or a promise of findings to follow."
    ),
    optional={
        "missing": (
            "Set only when part of the goal could not be done because something is not available to you: name the "
            "tool, permission, access or data you needed. Leave out when the step is complete."
        )
    },
)

# Appended to the system prompt for headless (automated) turns — scheduled
# query agent runs and Temporal workflow sessions — where no human can answer.
_HEADLESS_PROMPT_ADDENDUM = (
    "This conversation is an automated headless run: no human is present and nobody can reply. "
    "Never ask the user for confirmation, clarification, or approval, and never wait for input. "
    "Carry out the task exactly as directed by the prompt and any rendered skills, making "
    "reasonable decisions yourself where a skill leaves room. If an action is blocked because it "
    "requires interactive confirmation, note it in your summary and move on rather than retrying. "
    "External input requests cannot be answered in this run; report the block and any connection recovery guidance. "
    "Finish with a concise summary of what you did and found."
)

# Sits above the session digest wherever a top-level agent is given one. It says
# what the block is *for*, which is the part that changes behaviour: the digest
# alone reads as background, and a model treated it as background while planning
# the same fetches over again.
SESSION_MEMORY_PREAMBLE = (
    "Work already done earlier in this conversation follows. The findings are established — do not "
    "re-derive them — and any files listed are still present in the sandbox this conversation shares. "
    "When a task needs that data, process the file rather than fetching it again, and only "
    "gather what is genuinely missing."
)


def session_memory_message(digest: str) -> HumanMessage:
    """Carry the session digest as the *last* message, never in the system prompt.

    Prompt caching matches the longest common prefix, so anything that changes
    between turns invalidates everything after it. The digest grows every turn,
    and it used to sit in the system prompt -- the very first thing sent --
    which measured at **zero** cached input on a provider that otherwise
    returned 98% of it cached for an identical prefix. Putting the one part that
    always changes at the very end leaves everything before it cacheable, so the
    uncached remainder is the newest exchange and the digest itself.

    That ordering is the provider-agnostic half of caching: automatic prefix
    caches (DeepSeek, OpenAI, Gemini) need nothing else, and explicit-breakpoint
    caches (Anthropic) need a stable prefix before a breakpoint is worth
    placing. Trailing placement also reads naturally -- established facts
    immediately before the model answers.
    """
    return HumanMessage(
        content=f"{SESSION_MEMORY_PREAMBLE}\n\n{digest}",
        id=f"msg_{uuid.uuid4().hex}",
        # Tagged so cache-breakpoint placement can end the cached prefix just
        # before it: this is the one part that always differs between turns.
        additional_kwargs={chat_context.SESSION_MEMORY_KEY: True},
    )


def namespaced_thread_id(current_user: CurrentUser, thread_id: str) -> str:
    """Scope a client-supplied thread id to the authenticated user.

    The user id prefix is server-derived, so a client cannot reach another
    user's thread by guessing the thread id.
    """
    return thread_namespace(current_user.user.user_id, thread_id)


def thread_namespace(user_id: str, thread_id: str) -> str:
    """The same namespace, for callers holding an id rather than a request.

    Background work -- the session reaper -- has a stored ``user_id`` and no
    authenticated user to derive one from. One function so the two can never
    disagree about where a thread's state lives.
    """
    return f"user:{user_id}:thread:{thread_id}"


def build_turn_config(
    current_user: CurrentUser,
    thread_id: str,
    *,
    budget_controller: Any,
    headless: bool = False,
    bypass_confirmations: bool = False,
    turn_id: str = "",
) -> RunnableConfig:
    """Build the ``configurable`` a turn runs under.

    One builder for every surface that drives the graph -- the interactive turn
    and the headless one -- so the two cannot drift on what a turn is given.
    Notably ``thread_id`` is namespaced here rather than by the caller, which is
    what stops a surface from accidentally running against a raw client id
    (AGT-004).

    ``turn_id`` names the admitted turn this run belongs to, and is empty for
    headless runs, which have no event log and no admitted turn. It is what the
    orchestrator needs to distribute plan steps (AGT-018): the id addresses the
    log a distributed step writes its progress into and derives the workflow that
    schedules the fan-out. An empty one is therefore also the switch that keeps
    every headless surface on the in-process path.
    """
    return {
        "configurable": {
            "current_user": current_user,
            "thread_id": namespaced_thread_id(current_user, thread_id),
            "client_thread_id": thread_id,
            "headless": headless,
            # Re-checked on every bypassed call inside mcp_runtime; this only
            # says the caller asked for it.
            "bypass_confirmations": bypass_confirmations,
            "budget_controller": budget_controller,
            "turn_id": turn_id,
            # What the run's stored thinking is filed under (AGT-071). A step
            # running elsewhere is given the turn id, so it derives the same one.
            "run_id": turn_id or f"run_{uuid.uuid4().hex}",
        }
    }


async def load_thread_messages(current_user: CurrentUser, thread_id: str, *, limit: int) -> list[Any]:
    """Return the persisted LangChain messages for a user's chat thread.

    Ephemeral-tagged messages are filtered out here so they never reach the
    history API or (in future) the LLM context, even if some code path persists
    one — the tag is the single enforcement point.
    """
    graph = get_chat_graph()
    config = {"configurable": {"thread_id": namespaced_thread_id(current_user, thread_id)}}
    state = await graph.aget_state(config)
    values = getattr(state, "values", None) or {}
    messages = values.get("messages", [])
    if not isinstance(messages, list):
        return []
    visible = _collapse_ephemeral_continuations(messages)
    return visible[-limit:] if limit > 0 else []


def _collapse_ephemeral_continuations(messages: list[Any]) -> list[Any]:
    visible: list[Any] = []
    merge_next_ai = False
    for message in messages:
        if has_tag(message, MessageTag.EPHEMERAL):
            additional_kwargs = getattr(message, "additional_kwargs", None)
            if isinstance(additional_kwargs, dict) and additional_kwargs.get("continue_response") is True:
                merge_next_ai = True
            continue
        if merge_next_ai and isinstance(message, AIMessage):
            merge_next_ai = False
            if visible and isinstance(visible[-1], AIMessage):
                visible[-1] = _merge_ai_continuation(visible[-1], message)
            # When the merge target is absent (e.g. trimmed by the message cap),
            # discard the orphaned continuation rather than appending it as a
            # confusing standalone message.
            continue
        else:
            merge_next_ai = False
        visible.append(message)
    return visible


def _merge_ai_continuation(previous: AIMessage, continuation: AIMessage) -> AIMessage:
    previous_text = _strip_output_limit_notice(message_text(previous.content))
    continuation_text = message_text(continuation.content).lstrip()
    if not previous_text:
        merged_text = continuation_text
    elif not continuation_text:
        merged_text = previous_text
    else:
        merged_text = f"{previous_text}{CONTINUATION_MARKDOC}{continuation_text}"
    previous_details = previous.response_metadata.get("seizu_details", [])
    continuation_details = continuation.response_metadata.get("seizu_details", [])
    merged_details = (
        [
            *previous_details,
            *continuation_details,
        ]
        if isinstance(previous_details, list) and isinstance(continuation_details, list)
        else []
    )
    thinking_runs = [
        run
        for message in (previous, continuation)
        for run in message.response_metadata.get(chat_step_thinking.RUNS_METADATA_KEY, [])
    ]
    return AIMessage(
        content=merged_text,
        id=previous.id,
        additional_kwargs={**previous.additional_kwargs, **continuation.additional_kwargs},
        response_metadata={
            **previous.response_metadata,
            **continuation.response_metadata,
            **({"seizu_details": merged_details} if merged_details else {}),
            **({chat_step_thinking.RUNS_METADATA_KEY: thinking_runs} if thinking_runs else {}),
        },
    )


def _strip_output_limit_notice(response: str) -> str:
    return response.replace(_OUTPUT_LIMIT_NOTICE, "").replace(_OUTPUT_LIMIT_SUMMARY_NOTICE, "").rstrip()


async def _discard_thread_sandbox(graph: Any, namespaced_id: str) -> None:
    """Destroy the sandbox a thread suspended, if it still has one.

    Best effort throughout: a thread with no sandbox, an unreadable checkpoint
    and an already-reaped sandbox are all ordinary, and none of them is a reason
    to refuse to delete the thread.
    """
    try:
        snapshot = await graph.aget_state({"configurable": {"thread_id": namespaced_id}})
        sandbox_id = str((getattr(snapshot, "values", None) or {}).get("sandbox_id") or "")
    except Exception:
        logger.warning("could not read thread state to discard its sandbox", exc_info=True)
        return
    await sandbox_session.discard_sandbox(sandbox_id)


async def delete_thread_messages(current_user: CurrentUser, thread_id: str) -> None:
    """Permanently delete persisted LangGraph state for a user's chat thread."""
    await delete_thread_state(current_user.user.user_id, thread_id)


async def delete_thread_state(user_id: str, thread_id: str) -> None:
    """Delete a thread's checkpoint and the sandbox it suspended.

    Takes an id rather than a ``CurrentUser`` so the session reaper, which has
    no request behind it, deletes a thread by exactly the same path a user's own
    delete takes -- including killing the sandbox first.
    """
    graph = get_chat_graph()
    checkpointer = getattr(graph, "checkpointer", None)
    if checkpointer is None:
        raise RuntimeError("Chat graph does not expose a checkpointer")
    namespaced_id = thread_namespace(user_id, thread_id)
    # Before the checkpoint goes: it holds the only record of the thread's
    # suspended sandbox, which would otherwise sit paused, consuming
    # provider-side storage, with nothing left that could resume or find it.
    await _discard_thread_sandbox(graph, namespaced_id)
    async_delete = getattr(checkpointer, "adelete_thread", None)
    if callable(async_delete):
        await async_delete(namespaced_id)
        return
    sync_delete = getattr(checkpointer, "delete_thread", None)
    if callable(sync_delete):
        await asyncio.to_thread(sync_delete, namespaced_id)
        return
    raise RuntimeError("Chat checkpointer does not support thread deletion")


async def mock_agent_node(state: ChatState, _config: RunnableConfig) -> ChatState:
    last_user_message = _last_user_text(state["messages"])
    response = f"I received your message: {last_user_message}"
    ai_message = AIMessage(content=response, id=f"msg_{uuid.uuid4().hex}")
    writer = get_stream_writer()

    # The mock has no real model behind it; emit small chunks with a sleep so
    # the dev SSE path still feels like a stream and exercises the same client
    # code as a real provider.
    for chunk in _chunk_text(response):
        writer({"kind": "token", "content": chunk})
        await asyncio.sleep(0.03)

    return {"messages": [*_trim_messages(state["messages"], ai_message), ai_message]}


async def _chat_agent_node_with_session(state: ChatState, config: RunnableConfig) -> ChatState:
    """Run the turn, then suspend its sandbox.

    The session is opened lazily inside the node, so this only has work to do
    when a delegation actually happened. On the ordinary path the sandbox is
    paused and its id returned to the next turn, which resumes it and finds the
    data this turn gathered still on disk. A turn that raised keeps its sandbox
    if the thread already knows the id and destroys it otherwise -- see
    ``abandon_sandbox_session``. Without either, an error would leave a sandbox
    *running* until the provider reaped it.
    """
    with telemetry.skill_scope():
        try:
            update = await chat_agent_node(state, config)
        except BaseException:
            await sandbox_session.abandon_sandbox_session()
            raise
        teardown = await sandbox_session.close_sandbox_session()
        if teardown.opened:
            # Written even when empty -- omitting the key keeps a dead id rather
            # than clearing it, and the digest then advertises receipts under it.
            # A turn that opened nothing leaves the stored id alone. SBX-006.
            update["sandbox_id"] = teardown.suspended_id
        return update


async def chat_agent_node(state: ChatState, config: RunnableConfig) -> ChatState:
    # A turn asks for the same external inventory several times -- the system
    # prompt's capability listing, each skill render's dependency resolution --
    # and every ask is a transport per proxy. One discovery per turn (AGT-038).
    external_mcp.begin_discovery_scope()
    provider = _chat_provider()
    current_user = _current_user_from_config(config)
    resume_confirmation_id = _resume_confirmation_id(state["messages"])
    from reporting.services import chat_elicitations

    if elicitation_id := chat_elicitations.resume_id(state["messages"]):
        return await _resume_elicited_tool_turn(state, config, current_user, elicitation_id)
    if resume_confirmation_id:
        from reporting.services.report_store import elicitations

        linked = (
            await elicitations.for_confirmation(
                resume_confirmation_id,
                current_user.user.user_id,
                _client_thread_id_from_config(config),
            )
            if current_user is not None and settings.MCP_EXTERNAL_ELICITATION_ENABLED
            else None
        )
        if linked is not None:
            return await _resume_elicited_tool_turn(state, config, current_user, linked.elicitation_id)
        return await _resume_confirmed_tool_turn(state, config, current_user, resume_confirmation_id)
    if provider == "mock":
        return await mock_agent_node(state, config)
    # The single-agent path uses the sandbox too, and its loop is the
    # same shape as an orchestrator step: many tool calls, each spawning a
    # subagent that would otherwise start cold. One log per turn, over a ledger
    # that spans them, and the previous turn's sandbox resumed under it so the
    # files that ledger names are still readable.
    session_ledger = episodic_memory.start_session_ledger(
        state.get("session_memory"), turn=episodic_memory.turn_number(state["messages"])
    )
    episodic_memory.start_episode_log()
    stored_sandbox_id = state.get("sandbox_id") or ""
    sandbox_session.start_sandbox_session(
        resume_sandbox_id=stored_sandbox_id,
        persist=sandbox_persistence_allowed(config),
        thread=sandbox_thread_tag(config),
    )
    chat_budget.set_current_budget_controller(budget_controller_from_config(config))
    sandbox_tools.begin_agent_scope(purpose=_truncate_text(_last_user_request(state["messages"]), 300))

    # Before the history trim: how much of it fits is a property of the model.
    model = get_chat_model()
    history_summary = HistorySummary.from_state(state.get("history_summary"))
    messages, history_summary = _llm_context_with_summary(state["messages"], model, history_summary)
    writer = get_stream_writer()
    base_system_prompt = build_system_prompt(
        provider,
        current_user,
        model_id=_prompt_model_id("default"),
    )
    if _headless_from_config(config):
        base_system_prompt = f"{base_system_prompt}\n\n{_HEADLESS_PROMPT_ADDENDUM}"
    # What earlier turns already established. The model that decides whether to
    # delegate needs this as much as the sub-agent does: told only afterwards,
    # it still plans the re-fetch and the sub-agent merely discovers it was
    # unnecessary. Carried as a trailing message rather than in the system
    # prompt -- see session_memory_message.
    session_digest = episodic_memory.session_digest(session_ledger, sandbox_id=stored_sandbox_id)

    # One listing per turn — every consumer below (capability context, skill
    # specs, tool specs) works off this snapshot. No cross-turn cache: each
    # turn sees the live store, and a single ``list_enabled_*`` call covers
    # every read the turn needs.
    skills = await _list_chat_prompts(current_user)
    tools: list[Tool] = []
    progressive_disclosure = settings.CHAT_LLM_PROGRESSIVE_DISCLOSURE
    _always_disclosed_names = mcp_builtins.always_disclosed_tool_names() if progressive_disclosure else frozenset()
    # Carry forward tools the conversation already unlocked in earlier turns so a
    # resumed/follow-up turn can call them directly (the in-turn disclosure set
    # is otherwise reset each turn — see ChatState.disclosed_tools).
    disclosed_tool_names: set[str] = set(state.get("disclosed_tools") or []) if progressive_disclosure else set()
    # From the skills already listed above -- no second store read.
    # No up-front skill-tool disclosure here: this path has no signal for *which*
    # skills a turn will use, and the union of every enabled skill's declaration
    # is the catalogue rather than the need -- 1 bound tool (343 tokens) became
    # 43 (4,666) on a turn that may never render a skill at all. The orchestrated
    # path has that signal, because the plan names the skill.
    if not progressive_disclosure:
        tools = await _list_chat_tools(current_user)
    elif disclosed_tool_names or _always_disclosed_names:
        # Resolve the persisted names against the live store; names whose tool
        # no longer exists simply drop out.  Also fetch when always-disclosed
        # tools exist so they can appear in the capability context.
        tools = reachable_tools(await _list_chat_tools(current_user), skills)
        # A tool whose skill has been disabled since goes with it.
        disclosed_tool_names &= {tool.name for tool in tools}

    available_names = disclosed_tool_names | set(_always_disclosed_names)
    always_disclosed_tools = [t for t in tools if t.name in available_names] if progressive_disclosure else []
    capability_context = build_capability_context(
        skills,
        tools if not progressive_disclosure else None,
        available_tools=always_disclosed_tools,
    )
    if capability_context:
        base_system_prompt = f"{base_system_prompt}\n\n{capability_context}"

    skill_specs = _skill_tool_specs(skills)
    tool_specs: list[ChatToolSpec]
    if not progressive_disclosure:
        tool_specs = _mcp_tool_specs(tools)
    else:
        tool_specs = _disclosed_tool_specs(tools, available_names)
    # What a sub-agent this turn starts will have: everything this agent could
    # reach, with the same tools unlocked.
    set_disclosed_tools({spec.name for spec in tool_specs} if progressive_disclosure else ())
    chat_subagent.allow_subagents(
        chat_subagent.SubagentInheritance(
            config=config, tool_specs=[*skill_specs, *_mcp_tool_specs(tools)], tools=tools, skills=skills
        )
    )

    if session_digest:
        messages = [*messages, session_memory_message(session_digest)]

    action_count = 0
    action_summaries: list[str] = []
    executed_action_keys: set[str] = set()
    empty_retry_used = False
    repeated_action_retry_used = False
    tool_markup_retry_used = False
    terminal_response_retry_used = False
    locked_tool_retry_used = False
    response_is_broken = False
    response_hit_output_limit = False
    streamed_response = ""
    detail_events: list[dict[str, Any]] = []
    # Retry guidance for the *next* LLM call is appended to the system prompt
    # so it never appears as a mid-conversation SystemMessage (which several
    # provider adapters — most notably ChatAnthropic — discourage).
    pending_system_addendum = ""

    response = ""
    streamed_in_last_turn = ""
    while action_count < settings.CHAT_LLM_MAX_AUTO_ACTIONS:
        turn_system_prompt = _combined_system_prompt(base_system_prompt, pending_system_addendum)
        pending_system_addendum = ""
        post_action = bool(action_summaries)
        available_specs = _with_provider_tool_names([*skill_specs, *tool_specs, *_terminal_specs(post_action)])
        # Pre-action prose streams live (the fast path for a direct answer). Once
        # Seizu has run actions the model must finish through a structured
        # respond_to_user call; post-action prose is a stall, not streamed, so we
        # never ship un-retractable text.
        turn_writer = None if post_action else writer
        try:
            turn_result = await _run_llm_tool_turn(
                model,
                turn_system_prompt,
                messages,
                available_specs,
                config,
                turn_writer,
                phase="assistant",
                # A post-action turn ships no prose, but it still thinks -- and
                # it is the turn a viewer waits longest through. Details are the
                # one thing it can show without shipping text it may retract.
                detail_writer=writer,
            )
        except BudgetExceeded as exc:
            # Exhausting the run budget is an expected end to a long turn, not a
            # crash. The orchestrator has always degraded here; this loop used to
            # let the exception escape the node and kill the whole SSE stream, so
            # the user got an error instead of an answer built from the work
            # already done. Stop gathering and fall through to the forced
            # synthesis below, which spends the reserve held back for exactly this.
            controller = budget_controller_from_config(config)
            if controller is not None:
                controller.begin_finalization(str(exc))
            break
        ai_message = turn_result.message
        streamed_in_last_turn = turn_result.streamed
        streamed_response = streamed_in_last_turn
        detail_events.extend(turn_result.details)
        if turn_result.tool_markup_leaked:
            # The model wrote raw tool-call markup as text (already withheld from
            # the user). Retry once with corrective guidance, then degrade.
            if not tool_markup_retry_used:
                tool_markup_retry_used = True
                pending_system_addendum = tool_markup_retry_message(turn_result.leaked_tool_names)
                continue
            response = tool_markup_fallback()
            response_is_broken = True
            break
        unavailable = _unavailable_tool_call_results(ai_message, available_specs)
        load_first = load_skill_first_message(
            {result.request.name for result in unavailable} - available_names if progressive_disclosure else (), skills
        )
        if load_first and not locked_tool_retry_used:
            locked_tool_retry_used = True
            pending_system_addendum = load_first
            continue
        if unavailable:
            action_summaries.append(_tool_call_user_summary(unavailable, model))
            response = _blocked_tool_call_response(unavailable)
            break

        finish_request, requested = FINAL_ANSWER_TOOL.partition(_tool_call_requests(ai_message, available_specs))
        if not requested:
            # Structural completion: an explicit respond_to_user call (or, for a
            # pre-action turn, plain text) is the terminal answer. Post-action
            # plain text that skipped respond_to_user is a stall — nudge once to
            # act-or-finish, then accept whatever the model returns next.
            if finish_request is not None:
                response = FINAL_ANSWER_TOOL.result_text(finish_request) or _answer_text(ai_message)
            else:
                response = _answer_text(ai_message)
                if response and post_action and not terminal_response_retry_used:
                    terminal_response_retry_used = True
                    pending_system_addendum = _terminal_stall_retry_message(action_summaries, model)
                    response = ""
                    continue
            if response:
                if post_action and not streamed_response and writer is not None:
                    writer({"kind": "token", "content": response})
                    streamed_response = response
                response, appended, still_truncated, cont_details = await _auto_continue_answer(
                    model, messages, turn_system_prompt, response, turn_result.finish_reason, config, writer
                )
                streamed_response += appended
                detail_events.extend(cont_details)
                response, response_hit_output_limit = _append_output_limit_notice(
                    response, "length" if still_truncated else None, action_summaries
                )
                break
            if action_summaries:
                # Empty post-action turn: fall through to the forced synthesis below.
                break
            if not empty_retry_used:
                empty_retry_used = True
                pending_system_addendum = _initial_empty_response_retry_message()
                continue
            break

        remaining = settings.CHAT_LLM_MAX_AUTO_ACTIONS - action_count
        batch = requested[:remaining]
        repeated = [request for request in batch if _tool_request_key(request) in executed_action_keys]
        batch = [request for request in batch if _tool_request_key(request) not in executed_action_keys]
        if not batch:
            if repeated:
                if not repeated_action_retry_used:
                    repeated_action_retry_used = True
                    pending_system_addendum = _repeated_tool_call_retry_message(repeated, action_summaries, model)
                    continue
                response = _repeated_tool_call_fallback(repeated, action_summaries)
                response_is_broken = True
                break
            break

        # Prose emitted alongside a tool call is plan narration, not an answer.
        # Record it as a thinking detail so it survives a reload as narration
        # rather than leaking into the persisted answer body.
        narration = message_text(ai_message.content).strip()
        if narration:
            narration_detail = _planning_narration_detail_data(narration)
            detail_events.append(narration_detail)
            writer({"kind": "detail", "id": f"detail_{uuid.uuid4().hex}", "data": narration_detail})

        action_count += len(batch)
        executed_action_keys.update(_tool_request_key(request) for request in batch)
        batch_id = _confirmation_batch_id_for_requests(batch)
        # Emit "running" events before the batch so the UI shows each tool
        # immediately.  The same request.id is the SSE event id for both the
        # running and completed events; the AI SDK updates the part in-place.
        for request in batch:
            running_data = _tool_call_running_detail_data(request)
            writer({"kind": "detail", "id": request.id, "data": running_data})
        child_details: dict[str, list[dict[str, Any]]] = {}
        _child_detail_event_accumulator.set(child_details)
        results = await _run_tool_call_batch(
            batch,
            current_user,
            session_key=_client_thread_id_from_config(config),
            batch_id=batch_id,
            bypass_confirmations=_bypass_confirmations_from_config(config),
        )
        _child_detail_event_accumulator.set(None)
        for result in results:
            detail_data = _tool_call_detail_data(result)
            # A subagent handler (e.g. sandbox) records its inner-tool calls under
            # this tool's detail id.  Fold them into a single ``subagent`` entry with
            # a nested ``children`` array so the whole run is one collapsible section
            # that persists as a unit and survives a page reload.
            children = child_details.get(result.request.id)
            if children:
                detail_data["kind"] = "subagent"
                detail_data["children"] = children
            detail_events.append(detail_data)
            writer({"kind": "detail", "id": result.request.id, "data": detail_data})
        action_summaries.append(_tool_call_user_summary(results, model))
        blocked_results = _blocked_tool_call_results(results)
        tool_ai_message = _ai_message_for_tool_results(ai_message, results)
        messages = [
            *messages,
            tool_ai_message,
            *[
                ToolMessage(
                    content=result.content,
                    name=_llm_tool_name(result.request.spec),
                    tool_call_id=result.request.id,
                    id=f"msg_{uuid.uuid4().hex}",
                )
                for result in results
            ],
        ]
        messages = _trim_inner_loop_messages(
            messages,
            model=model,
            max_tokens=_budgeted_context_max_tokens(config, base_max_tokens=chat_context.history_token_budget(model)),
        )
        if blocked_results:
            response = _blocked_tool_call_response(blocked_results)
            break
        if progressive_disclosure:
            newly_disclosed = _newly_disclosed_tool_names(results)
            if newly_disclosed:
                disclosed_tool_names.update(newly_disclosed)
                if not tools:
                    tools = reachable_tools(await _list_chat_tools(current_user), skills)
                available_names |= disclosed_tool_names
                tool_specs = _disclosed_tool_specs(tools, available_names)
                set_disclosed_tools({spec.name for spec in tool_specs})

    if not response and action_summaries and not response_is_broken:
        synthesis_system_prompt = _combined_system_prompt(
            base_system_prompt, _final_synthesis_retry_message(action_summaries)
        )
        # allow_reserve: this is the final synthesis the reserve is held back for.
        # Without it a turn that used its normal allowance cannot say anything at
        # all about the work it did.
        try:
            # Asked twice at most: a model cut off mid-investigation can spend
            # its first reply reasoning about the next call and write nothing.
            for _ in range(2):
                turn_result = await _run_llm_tool_turn(
                    model,
                    synthesis_system_prompt,
                    messages,
                    [],
                    config,
                    None,
                    detail_writer=writer,
                    allow_reserve=True,
                    phase="assistant",
                )
                streamed_in_last_turn = turn_result.streamed
                streamed_response = streamed_in_last_turn
                detail_events.extend(turn_result.details)
                response = _answer_text(turn_result.message)
                if response:
                    break
        except BudgetExceeded:
            # Even the reserve is gone. _empty_response_fallback below summarizes
            # the actions that ran, which beats failing the turn outright.
            response = ""
        if response and _internal_action_transcript_leaked(response):
            retry_prompt = _combined_system_prompt(
                synthesis_system_prompt,
                _action_transcript_retry_message(),
            )
            try:
                turn_result = await _run_llm_tool_turn(
                    model,
                    retry_prompt,
                    messages,
                    [],
                    config,
                    None,
                    detail_writer=writer,
                    allow_reserve=True,
                    phase="assistant",
                )
                final_message = turn_result.message
                streamed_in_last_turn = turn_result.streamed
                streamed_response = streamed_in_last_turn
                detail_events.extend(turn_result.details)
                response = _answer_text(final_message)
            except BudgetExceeded:
                # Keep the leaky draft rather than nothing; it still answers.
                pass
        if response:
            if writer is not None and not streamed_response:
                writer({"kind": "token", "content": response})
                streamed_response = response
            response, appended, still_truncated, cont_details = await _auto_continue_answer(
                model, messages, synthesis_system_prompt, response, turn_result.finish_reason, config, writer
            )
            streamed_response += appended
            detail_events.extend(cont_details)
            response, response_hit_output_limit = _append_output_limit_notice(
                response, "length" if still_truncated else None, action_summaries
            )
        else:
            response_is_broken = True

    if not response:
        response = _empty_response_fallback(action_summaries)
        response_is_broken = True

    ai_message = finalize_assistant_message(
        response=response,
        streamed=streamed_response,
        writer=writer,
        details=detail_events,
        output_limit=response_hit_output_limit,
        broken=response_is_broken,
        extra_metadata=_run_metadata(config, state, failed=response_is_broken),
    )
    state_update: ChatState = {"messages": [*_trim_messages(state["messages"], ai_message), ai_message]}
    # Carry this turn's findings and saved files to the next one. Written even
    # when nothing was added, so an older serialized form is replaced by the
    # current one rather than being re-parsed every turn.
    state_update["session_memory"] = session_ledger.to_state()
    # Carry the condensed history forward. Without this the boundary would be
    # recomputed from nothing every turn, which is the prefix churn compaction
    # exists to avoid.
    if history_summary.text:
        state_update["history_summary"] = history_summary.to_state()
    if progressive_disclosure and disclosed_tool_names:
        # Persist the union so a later turn (including one resuming after an
        # interrupted turn) keeps tools this conversation already unlocked.
        state_update["disclosed_tools"] = sorted(disclosed_tool_names)
    return state_update


def _answer_text(message: AIMessage) -> str:
    """What the message says to the user; empty when that is only whitespace."""
    text = message_text(message.content)
    return text if text.strip() else ""


def _run_metadata(config: RunnableConfig, state: ChatState, *, failed: bool) -> dict[str, Any]:
    controller = budget_controller_from_config(config)
    if controller is not None and controller.finalizing:
        status = "budget_exhausted"
    else:
        status = "failed" if failed else "completed"
    errors = list(state.get("run_errors") or [])
    if failed:
        errors.append("The assistant could not produce a complete response.")
    return {
        "seizu_run_status": status,
        **({"seizu_budget": controller.snapshot()} if controller is not None else {}),
        **({"seizu_run_errors": errors} if errors else {}),
    }


def finalize_assistant_message(
    *,
    response: str,
    streamed: str,
    writer: Callable[[dict[str, Any]], None] | None,
    details: list[dict[str, Any]] | None = None,
    output_limit: bool = False,
    broken: bool = False,
    extra_metadata: dict[str, Any] | None = None,
) -> AIMessage:
    """Reconcile streamed text with the final response and build the persisted
    assistant message.

    Shared by the single-agent terminal (``chat_agent_node``) and the
    orchestrated terminal (``synthesizer_node``) so the "Continue response"
    signal (``finish_reason``/``seizu_output_limit``) and the ``seizu_details``
    trace are emitted identically regardless of which path produced the turn.

    Streaming contract: LLM text is already on the wire as chunks arrived;
    synthetic fallbacks and any tail not yet streamed are emitted here as a
    single delta, and the persisted content is synced to match the wire.
    """
    if writer is not None and response and response != streamed:
        if not streamed:
            writer({"kind": "token", "content": response})
        elif response.startswith(streamed):
            tail = _stream_tail(streamed, response[len(streamed) :])
            writer({"kind": "token", "content": tail})
            response = f"{streamed}{tail}"
        else:
            tail = _stream_tail(streamed, response, separator="\n\n")
            writer({"kind": "token", "content": tail})
            response = f"{streamed}{tail}"
    if output_limit and writer is not None:
        writer({"kind": "finish_reason", "finish_reason": "length"})

    response_metadata: dict[str, Any] = dict(extra_metadata or {})
    if details:
        response_metadata["seizu_details"] = details
    if output_limit:
        response_metadata["seizu_output_limit"] = True
    ai_message = AIMessage(
        content=response,
        id=f"msg_{uuid.uuid4().hex}",
        response_metadata=response_metadata,
    )
    if broken:
        tag_message(ai_message, MessageTag.BROKEN)
    return ai_message


def _stream_tail(streamed: str, tail: str, *, separator: str = " ") -> str:
    """Return a stream delta that does not jam two text segments together."""
    if not streamed or not tail:
        return tail
    if streamed[-1].isspace() or tail[0].isspace():
        return tail
    if streamed[-1] in "([{/" or tail[0] in ".,;:!?)]}/":
        return tail
    return f"{separator}{tail}"


def _combined_system_prompt(base: str, addendum: str) -> str:
    if not addendum:
        return base
    return f"{base}\n\n{addendum}"


# --- Auto-continuation of length-truncated answers ----------------------------

# How much of the prior answer's tail to quote back as the exact continuation
# point, and how many leading continuation chars to buffer while trimming any
# text the model repeats from that tail.
_CONTINUATION_CONTEXT_CHARS = 600
_CONTINUATION_OVERLAP_CAP = 400


def _trim_overlap(prior: str, continuation: str) -> str:
    """Drop the longest prefix of *continuation* that repeats the tail of *prior*.

    Models often re-emit the last sentence or two when asked to continue; trimming
    the verbatim overlap makes the stitched seam invisible. Exact-match only, so
    genuinely new content is never deleted.
    """
    limit = min(len(prior), len(continuation), _CONTINUATION_OVERLAP_CAP)
    for size in range(limit, 0, -1):
        if prior.endswith(continuation[:size]):
            return continuation[size:]
    return continuation


class _ContinuationStitcher:
    """Wraps a continuation turn's token stream: holds back the leading window
    until the overlap with the prior answer is trimmed, then passes tokens through
    live. ``emitted`` is the (trimmed) text actually sent to the user."""

    def __init__(self, prior: str, writer: Callable[[dict[str, Any]], None]) -> None:
        self._prior = prior
        self._writer = writer
        self._buffer = ""
        self._resolved = False
        self.emitted = ""

    def feed_token(self, delta: str) -> None:
        if self._resolved:
            self._emit(delta)
            return
        self._buffer += delta
        if len(self._buffer) >= _CONTINUATION_OVERLAP_CAP:
            self._resolve()

    def _resolve(self) -> None:
        self._resolved = True
        trimmed = _trim_overlap(self._prior, self._buffer)
        self._buffer = ""
        self._emit(trimmed)

    def _emit(self, text: str) -> None:
        if text:
            self._writer({"kind": "token", "content": text})
            self.emitted += text

    def flush(self) -> str:
        if not self._resolved:
            self._resolve()
        return self.emitted


def _stitch_writer(
    real_writer: Callable[[dict[str, Any]], None], prior: str
) -> tuple[Callable[[dict[str, Any]], None], _ContinuationStitcher]:
    stitcher = _ContinuationStitcher(prior, real_writer)

    def wrapped(chunk: dict[str, Any]) -> None:
        if isinstance(chunk, dict) and chunk.get("kind") == "token":
            stitcher.feed_token(str(chunk.get("content", "")))
        else:
            real_writer(chunk)

    return wrapped, stitcher


def _continuation_prompt(prior_tail: str) -> str:
    return (
        "Your previous message was cut off by the output limit. Continue it from exactly where it stopped — "
        "resume mid-sentence or mid-structure if needed. Do not repeat any text you already wrote, do not add a "
        "preamble, recap, or closing remark, and do not restate headings or list markers already shown. If you were "
        "inside a code block, table, or list, continue it seamlessly.\n\n"
        f"The end of what you have written so far (continue immediately after this):\n{prior_tail}"
    )


async def _auto_continue_answer(
    model: ChatModel,
    context_messages: list[BaseMessage],
    system_prompt: str,
    response: str,
    finish_reason: str | None,
    config: RunnableConfig,
    writer: Callable[[dict[str, Any]], None] | None,
    *,
    allow_reserve: bool = False,
) -> tuple[str, str, bool, tuple[dict[str, Any], ...]]:
    """Auto-continue an output-limit-truncated answer, stitching the pieces.

    Loops up to ``CHAT_LLM_MAX_CONTINUATIONS`` while the model keeps hitting the
    length limit, trims the repeated overlap at each seam, and stops early if a
    continuation adds no new text (the no-progress / anti-loop guard) or the
    stitched response would exceed ``CHAT_LLM_MAX_RESPONSE_CHARS``. Returns the
    full response, the text appended (so the caller can extend ``streamed``),
    whether it is *still* truncated after the budget, and any reasoning details.
    Only runs when streaming (``writer`` set); sub-agent/worker turns skip it.
    """
    max_loops = settings.CHAT_LLM_MAX_CONTINUATIONS
    max_chars = settings.CHAT_LLM_MAX_RESPONSE_CHARS
    details: list[dict[str, Any]] = []
    appended = ""
    loops = 0
    while (
        writer is not None
        and max_loops > 0
        and _is_output_limit_finish_reason(finish_reason)
        and loops < max_loops
        and (max_chars <= 0 or len(response) < max_chars)
    ):
        loops += 1
        prior_tail = response[-_CONTINUATION_CONTEXT_CHARS:]
        continuation_messages: list[BaseMessage] = [
            *context_messages,
            AIMessage(content=response, id=f"msg_{uuid.uuid4().hex}"),
            HumanMessage(content=_continuation_prompt(prior_tail), id=f"msg_{uuid.uuid4().hex}"),
        ]
        stitch_writer, stitcher = _stitch_writer(writer, response)
        try:
            turn = await _run_llm_tool_turn(
                model,
                system_prompt,
                continuation_messages,
                [],
                config,
                stitch_writer,
                allow_reserve=allow_reserve,
                phase="assistant:continuation",
                # Request the cap explicitly rather than inheriting the provider's
                # default: it is what the budget already reserves for this turn, and
                # a known cap is what lets _effective_finish_reason tell a
                # continuation that was itself cut off from one that finished.
                # Clamped to what the model accepts -- above a provider's ceiling
                # the request is refused, not quietly reduced.
                max_output_tokens=chat_context.max_output_tokens(model),
            )
        except BudgetExceeded:
            # A continuation extends an answer the user already has; it is never
            # worth failing the turn for. Stop here and let the caller report the
            # response as still truncated.
            break
        added = stitcher.flush()
        details.extend(turn.details)
        finish_reason = turn.finish_reason
        if not added.strip():
            break  # no progress -> stop rather than loop
        response += added
        appended += added
    still_truncated = _is_output_limit_finish_reason(finish_reason)
    return response, appended, still_truncated, tuple(details)


@dataclass(frozen=True)
class _ConfirmResolution:
    # "run": ``to_run`` holds approved confirmations to execute now.
    # "wait": still pending approvals in the batch — surface message, don't run.
    # "abort": denied/expired/not-found/already-executed — surface message, don't run.
    kind: Literal["run", "wait", "abort"]
    message: str = ""


async def _collect_confirmations_to_run(
    confirmation_id: str,
    authed_user: CurrentUser,
    client_thread_id: str | None,
) -> tuple[list[ActionConfirmation], _ConfirmResolution]:
    """Validate a confirmation and collect the approved batch to execute.

    Centralizes the security-sensitive checks (ownership, expiry, approval,
    batch completeness) shared by the single-agent resume path and the
    orchestrated mid-plan resume path, so the rules cannot drift between them.
    """
    confirmation = await report_store.get_action_confirmation(confirmation_id, user_id=authed_user.user.user_id)
    if confirmation is None:
        return [], _ConfirmResolution("abort", "Seizu could not find that action confirmation.")
    if confirmation.source != "chat" or confirmation.session_key != client_thread_id:
        return [], _ConfirmResolution(
            "abort", "That action confirmation does not belong to this chat thread, so Seizu did not run it."
        )
    if action_confirmations.is_expired(confirmation) and confirmation.status != "executed":
        return [], _ConfirmResolution("abort", "That action confirmation has expired, so Seizu did not run it.")
    if confirmation.status not in ("approved", "executed"):
        return [], _ConfirmResolution("abort", "That action is not approved, so Seizu did not run it.")

    # Collect the full batch — all confirmations that share the same batch_id.
    # If this is a legacy confirmation with no batch_id, run only it.
    batch_id = confirmation.batch_id
    if batch_id:
        batch = await report_store.list_batch_action_confirmations(
            user_id=authed_user.user.user_id,
            batch_id=batch_id,
        )
        batch = [c for c in batch if c.source == "chat" and c.session_key == client_thread_id]
        pending = [c for c in batch if c.status == "pending" and not action_confirmations.is_expired(c)]
        if pending:
            n = len(pending)
            noun = "approval" if n == 1 else "approvals"
            return [], _ConfirmResolution(
                "wait",
                f"Waiting for {n} more {noun} before proceeding. "
                "Use the confirmation panel or URLs to approve the remaining actions.",
            )
        denied = [c for c in batch if c.status == "denied"]
        # Only count a confirmation as blocking-expired when it still needed a
        # decision — executed items have already run and must not abort the batch.
        expired = [c for c in batch if c.status in ("pending", "approved") and action_confirmations.is_expired(c)]
        if denied or expired:
            reason = "denied" if denied else "expired"
            return [], _ConfirmResolution(
                "abort", f"One or more actions in this approval batch were {reason}, so Seizu did not run the batch."
            )
        to_run = [c for c in batch if c.status == "approved"]
    else:
        to_run = [confirmation] if confirmation.status == "approved" else []

    if not to_run:
        return [], _ConfirmResolution("abort", "All actions in this batch have already been executed.")
    return to_run, _ConfirmResolution("run")


async def _execute_confirmations(
    to_run: list[ActionConfirmation],
    authed_user: CurrentUser,
) -> tuple[list[tuple[str, str]], list[str], list[dict[str, Any]]]:
    """Atomically claim and execute approved confirmations.

    Returns ``(outcomes, errors, detail_events)`` where ``outcomes`` are
    ``(tool_name, result_text)`` pairs. The claim step ensures each approved
    action runs at most once even under concurrent resumes.
    """
    outcomes: list[tuple[str, str]] = []  # (tool_name, result_text)
    errors: list[str] = []
    detail_events: list[dict[str, Any]] = []

    async def _run_one(c: ActionConfirmation) -> None:
        claimed = await report_store.claim_action_confirmation_for_execution(
            c.confirmation_id,
            authed_user.user.user_id,
        )
        if claimed is None:
            errors.append(f"`{c.tool_name}`: action was already executed or is no longer approved")
            return
        outcome = await mcp_runtime.call_tool_for_chat(
            authed_user,
            c.tool_name,
            c.arguments,
            gate_permission=Permission.CHAT_TOOLS_CALL,
            chat_safe_only=True,
            include_chat_only=True,
            result_max_rows=settings.CHAT_TOOL_RESULT_MAX_ROWS,
            result_max_bytes=settings.CHAT_TOOL_RESULT_MAX_BYTES,
            # The confirmation was approved and claimed just above; run it without
            # re-entering the gate (which, with no confirmation_source, would now
            # fail closed).
            confirmation_pre_approved=True,
        )
        if outcome.blocked is not None:
            errors.append(f"`{c.tool_name}`: {_blocked_tool_call_body(outcome.text)}")
            detail = _confirmation_tool_detail_data(c, outcome.text, status="blocked")
            if outcome.blocked == ChatBlockReason.INPUT_REQUIRED:
                detail["elicitation_ids"] = json.loads(outcome.text)["elicitation_ids"]
            detail_events.append(detail)
        elif error_text := _tool_result_error_text(outcome.text):
            errors.append(f"`{c.tool_name}`: {error_text}")
            detail_events.append(_confirmation_tool_detail_data(c, outcome.text, status="blocked"))
        else:
            outcomes.append((c.tool_name, outcome.text))
            detail_events.append(_confirmation_tool_detail_data(c, outcome.text, status="completed"))

    max_parallel = settings.CHAT_LLM_MAX_PARALLEL_TOOL_CALLS
    semaphore = asyncio.Semaphore(max_parallel) if max_parallel > 0 else None

    async def _run_one_limited(c: ActionConfirmation) -> None:
        if semaphore is None:
            await _run_one(c)
            return
        async with semaphore:
            await _run_one(c)

    await asyncio.gather(*(_run_one_limited(c) for c in to_run))
    return outcomes, errors, detail_events


async def _resume_elicited_tool_turn(
    state: ChatState,
    config: RunnableConfig,
    current_user: CurrentUser | None,
    elicitation_id: str,
) -> ChatState:
    from reporting.services import chat_elicitations

    writer = get_stream_writer()
    details = []
    if current_user is None:
        response = "The input request requires an authenticated user."
    else:
        kind, response = await chat_elicitations.resume(
            elicitation_id,
            current_user,
            _client_thread_id_from_config(config),
        )
        detail = await chat_elicitations.resume_detail(elicitation_id, current_user, kind, response)
        if detail is not None:
            details.append(detail)
            writer({"kind": "detail", "id": f"elicitation-{elicitation_id}", "data": detail})
        if kind == "run" and _chat_provider() != "mock":
            model = get_chat_model()
            # The tool result is an action that has run, so the base system prompt
            # requires the answer to arrive through respond_to_user. Offering it
            # here is what lets that answer be read (AGT-057).
            specs = _with_provider_tool_names(_terminal_specs(True))
            result = await _run_llm_tool_turn(
                model,
                _combined_system_prompt(
                    build_system_prompt(_chat_provider(), current_user),
                    "The owner answered the external input request. Summarize the tool result. "
                    "Do not call any data-fetching tool.",
                ),
                [
                    *_llm_context_messages(state["messages"], model),
                    HumanMessage(content="External tool result:\n" + response),
                ],
                specs,
                config,
                writer,
                phase="assistant",
            )
            finish_request, _ = FINAL_ANSWER_TOOL.partition(_tool_call_requests(result.message, specs))
            answer = (
                (FINAL_ANSWER_TOOL.result_text(finish_request) if finish_request is not None else "")
                or message_text(result.message.content)
                # The owner is waiting on the answer their input unblocked, so a
                # turn that produced none reports the result itself. Persisting an
                # empty message instead loses the turn: an empty assistant message
                # is dropped from history, and the parked tool detail then has no
                # recorded outcome to settle against (AGT-057).
                or "The external input request was answered.\n\nResult:\n" + response
            )
            if answer != result.streamed:
                if not result.streamed:
                    writer({"kind": "token", "content": answer})
                elif answer.startswith(result.streamed):
                    writer({"kind": "token", "content": _stream_tail(result.streamed, answer[len(result.streamed) :])})
                else:
                    writer({"kind": "token", "content": _stream_tail(result.streamed, answer, separator="\n\n")})
            return _chat_state_with_ai_response(state, answer, details=[*details, *result.details])
    writer({"kind": "token", "content": response})
    return _chat_state_with_ai_response(state, response, details=details)


async def _resume_confirmed_tool_turn(
    state: ChatState,
    config: RunnableConfig,
    current_user: CurrentUser | None,
    confirmation_id: str,
) -> ChatState:
    writer = get_stream_writer()
    if current_user is None:
        response = "Seizu could not resume the action because the current user is not authenticated."
        writer({"kind": "token", "content": response})
        return _chat_state_with_ai_response(state, response)

    # Capture as a non-optional type for the shared helpers below.
    authed_user: CurrentUser = current_user
    client_thread_id = _client_thread_id_from_config(config)
    to_run, resolution = await _collect_confirmations_to_run(confirmation_id, authed_user, client_thread_id)
    if resolution.kind != "run":
        writer({"kind": "token", "content": resolution.message})
        return _chat_state_with_ai_response(state, resolution.message)

    action_word = "action" if len(to_run) == 1 else "actions"
    writer({"kind": "token", "content": f"Running approved {action_word}...\n\n"})

    outcomes, errors, detail_events = await _execute_confirmations(to_run, authed_user)
    for detail_data in detail_events:
        writer({"kind": "detail", "id": f"detail_{uuid.uuid4().hex}", "data": detail_data})

    if errors and not outcomes:
        response = "The approved action(s) could not be executed:\n" + "\n".join(f"- {e}" for e in errors)
        writer({"kind": "token", "content": response})
        return _chat_state_with_ai_response(state, response, details=detail_events)

    provider = _chat_provider()
    # Budgeted in tokens against the model that will read it, and shared between
    # however many actions were approved together.
    resume_model = _context_model()
    combined_budget = _context_block_tokens(resume_model, _COMBINED_RESULT_BUDGET_DIVISOR)
    per_result = max(1, combined_budget // max(1, len(outcomes)))
    combined_results = "\n\n".join(
        f"`{name}`:\n{_truncate_text(text, _context_chars(resume_model, text, per_result))}" for name, text in outcomes
    )
    if errors:
        combined_results += "\n\nThe following actions could not be executed:\n" + "\n".join(f"- {e}" for e in errors)

    if provider == "mock":
        response = "Approved action(s) completed."
        if errors:
            response += "\n\nSome approved actions could not be executed."
        writer({"kind": "token", "content": response})
        return _chat_state_with_ai_response(state, response, details=detail_events)

    model = get_chat_model()
    n_ran = len(outcomes)
    summary_note = (
        "The user approved the pending Seizu actions. Summarize the completed tool results concisely."
        if n_ran > 1
        else "The user approved the pending Seizu action. Summarize the completed tool result concisely."
    )
    system_prompt = _combined_system_prompt(
        build_system_prompt(
            provider,
            current_user,
            model_id=_prompt_model_id("default"),
        ),
        f"{summary_note} Do not call additional tools in this resume turn.",
    )
    context = [
        *_llm_context_messages(state["messages"], model),
        HumanMessage(
            content=(
                "Approved Seizu tool(s) ran with result(s):\n\n"
                + _truncate_text(
                    combined_results,
                    _context_chars(resume_model, combined_results, combined_budget * 2),
                )
            ),
            id=f"msg_{uuid.uuid4().hex}",
        ),
    ]
    turn_result = await _run_llm_tool_turn(model, system_prompt, context, [], config, writer, phase="assistant")
    detail_events.extend(turn_result.details)
    response = message_text(turn_result.message.content) or (
        "Approved action(s) completed.\n\nResult:\n"
        + _truncate_text(
            combined_results,
            _context_chars(
                resume_model,
                combined_results,
                _context_block_tokens(resume_model, _TOOL_RESULT_BUDGET_DIVISOR),
            ),
        )
    )
    response, hit_output_limit = _append_output_limit_notice(response, turn_result.finish_reason)
    streamed = turn_result.streamed
    if response and response != streamed:
        if not streamed:
            writer({"kind": "token", "content": response})
        elif response.startswith(streamed):
            writer({"kind": "token", "content": _stream_tail(streamed, response[len(streamed) :])})
        else:
            writer({"kind": "token", "content": _stream_tail(streamed, response, separator="\n\n")})
    if hit_output_limit:
        writer({"kind": "finish_reason", "finish_reason": "length"})
    return _chat_state_with_ai_response(state, response, details=detail_events, output_limit=hit_output_limit)


def _chat_state_with_ai_response(
    state: ChatState,
    response: str,
    *,
    details: list[dict[str, Any]] | None = None,
    output_limit: bool = False,
) -> ChatState:
    response_metadata: dict[str, Any] = {}
    if details:
        response_metadata["seizu_details"] = details
    if output_limit:
        response_metadata["seizu_output_limit"] = True
    ai_message = AIMessage(
        content=response,
        id=f"msg_{uuid.uuid4().hex}",
        response_metadata=response_metadata,
    )
    return {"messages": [*_trim_messages(state["messages"], ai_message), ai_message]}


# DeepSeek-family models sometimes emit their tool-call protocol tokens as
# literal text instead of the API parsing them into structured ``tool_calls``
# (observed with deepseek-v4-pro, whose markup looks like ``<｜｜DSML｜｜invoke
# name=...>``). Every such marker starts ``<`` or ``</`` immediately followed by
# the fullwidth vertical bar U+FF5C, which never appears that way in legitimate
# assistant markdown — so it is a reliable, low-false-positive signal.
# Note: ｜ is the fullwidth bar, NOT an ASCII '|' — an ASCII pipe here would
# turn the pattern into the alternation "</" or "" and match everywhere.
_TOOL_MARKUP_RE = re.compile("</?｜")


def _strip_tool_markup(text: str) -> str:
    """Drop everything from the first leaked tool-call marker onward."""
    match = _TOOL_MARKUP_RE.search(text)
    return text[: match.start()] if match else text


# Seizu tool/skill names follow the ``group__action`` convention, which never
# occurs in ordinary prose — so scanning the leaked region for it recovers the
# tool the model tried to call without parsing the proprietary markup grammar.
_TOOL_NAME_RE = re.compile(r"[a-z][a-z0-9_]*__[a-z0-9_]+")


def detect_tool_markup(text: str) -> tuple[bool, tuple[str, ...]]:
    """Whether a model wrote tool-call markup as prose, and which tools."""
    if not _TOOL_MARKUP_RE.search(text):
        return False, ()
    return True, _leaked_tool_names(text)


def _leaked_tool_names(text: str) -> tuple[str, ...]:
    """Best-effort tool names the model tried to call in leaked markup."""
    match = _TOOL_MARKUP_RE.search(text)
    region = text[match.start() :] if match else text
    seen: list[str] = []
    for name in _TOOL_NAME_RE.findall(region):
        if name not in seen:
            seen.append(name)
    return tuple(seen[:5])


class _ToolMarkupFilter:
    """Withhold leaked tool-call protocol markup from the streamed output.

    Holds back a trailing partial ``<...`` so a marker split across stream chunks
    is never shown, and once a marker appears suppresses everything after it.
    ``detected`` reports whether any markup was seen.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self.detected = False

    def feed(self, delta: str) -> str:
        if self.detected:
            return ""
        self._buffer += delta
        match = _TOOL_MARKUP_RE.search(self._buffer)
        if match:
            self.detected = True
            safe = self._buffer[: match.start()]
            self._buffer = ""
            return safe
        # Hold back only a dangling unclosed ``<...`` (a possible marker prefix).
        cut = self._buffer.rfind("<")
        if cut != -1 and ">" not in self._buffer[cut:]:
            safe, self._buffer = self._buffer[:cut], self._buffer[cut:]
            return safe
        safe, self._buffer = self._buffer, ""
        return safe

    def flush(self) -> str:
        if self.detected:
            return ""
        safe, self._buffer = self._buffer, ""
        return safe


async def _run_llm_tool_turn(
    model: ChatModel,
    system_prompt: str,
    messages: list[BaseMessage],
    tools: list[ChatToolSpec],
    *args: Any,
    phase: str = "worker",
    **kwargs: Any,
) -> LLMTurnResult:
    """One model call, traced.

    A wrapper rather than a span threaded through the body below: the call it
    measures streams through a few hundred lines with several exits, and a
    context manager here closes the span on all of them. The figures it records
    are ones the result already carries (AGT-026).
    """
    profile_spec = model_profiles.current_spec(phase.split(":")[0])
    with telemetry.span(
        f"llm {phase}",
        phase=phase,
        role=phase.split(":")[0],
        model=chat_context.model_name_of(model),
        tool_count=len(tools),
        model_profile_id=profile_spec.profile_id if profile_spec else "",
        model_profile_name=profile_spec.profile_name if profile_spec else "",
        model_profile_version=profile_spec.profile_version if profile_spec else 0,
        system_prompt=telemetry.prompt(system_prompt),
        input_messages=telemetry.prompt(_telemetry_messages(messages)),
    ) as current:
        result = await _run_llm_tool_turn_inner(model, system_prompt, messages, tools, *args, phase=phase, **kwargs)
        telemetry.set_attributes(
            current,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            # Both, because a stage that is slow for its output size is usually
            # thinking rather than writing, and the two are billed as one number
            # (AGT-033). The effort is read off the model, so it says what the
            # provider was told rather than what was configured.
            reasoning_tokens=result.reasoning_tokens,
            reasoning_effort=chat_models.applied_reasoning_effort(model),
            # The thinking itself, for reading back when the question is what a
            # stage deliberated over. Content, so opt-in like every other
            # (AGT-026).
            reasoning=telemetry.content(result.reasoning_text),
            cost_usd=result.cost_usd,
            cache_read_tokens=result.cache_read_tokens,
            usage_estimated=result.usage_estimated,
            finish_reason=result.finish_reason or "",
            provider_finish_reason=result.provider_finish_reason or "",
            response=telemetry.content(message_text(result.message.content)),
        )
        return result


async def _run_llm_tool_turn_inner(
    model: ChatModel,
    system_prompt: str,
    messages: list[BaseMessage],
    tools: list[ChatToolSpec],
    config: RunnableConfig,
    writer: Callable[[dict[str, Any]], None] | None = None,
    *,
    detail_writer: Callable[[dict[str, Any]], None] | None = None,
    allow_reserve: bool = False,
    phase: str = "worker",
    max_output_tokens: int | None = None,
    _context_retry: bool = False,
) -> LLMTurnResult:
    """Run one LLM turn, streaming text deltas via *writer* as they arrive.

    Streaming policy: text deltas stream as they arrive, even when tools are
    available. Tool-call chunks are still detected so the caller can avoid
    treating them as user-visible text, but the visible response should progress
    while details and tool activity are emitted.

    Returns the merged message, the concatenation of deltas already shipped,
    and any provider finish reason observed while streaming. The streamed text
    lets the caller avoid re-emitting the final response when it matches.

    ``detail_writer`` receives detail events (the model's thinking) for a caller
    that streams no user-visible text: a worker step, a summary pass, a
    post-action turn. Without it those stages are the ones with the most
    thinking and the least to show for it, since ``writer`` is both the text
    channel and the detail channel and they must switch it off to keep
    un-retractable prose out of the answer.
    """
    runnable = model
    bind_tools = getattr(model, "bind_tools", None)
    tool_schemas = [_langchain_tool_schema(tool) for tool in tools]
    if tools and callable(bind_tools):
        runnable = bind_tools(tool_schemas)

    controller = budget_controller_from_config(config)
    output_ceiling = max(1, max_output_tokens if max_output_tokens is not None else settings.CHAT_LLM_MAX_TOKENS)
    # The one place the whole request exists in one scope, and therefore the only
    # place it can be checked as a whole. Every caller's own cap bounds part of
    # it; this bounds the request the provider will actually receive.
    #
    # Fitted against the *ceiling*: the window has to hold whatever the model is
    # allowed to return. What is reserved below is a different number, and
    # deliberately so -- see BudgetController.projected_output_tokens.
    messages = _fit_messages_to_window(model, system_prompt, messages, tool_schemas, max_output_tokens=output_ceiling)
    estimated_input = estimate_tokens(model, system_prompt, messages, tool_schemas)
    reservation = None
    estimated_output = 0
    if controller is not None:
        estimated_output = controller.projected_output_tokens(phase, output_ceiling)
        reservation = await controller.reserve(
            estimated_input_tokens=estimated_input,
            estimated_output_tokens=estimated_output,
            estimated_cost_usd=controller.project_cost_usd(model, estimated_input, estimated_output),
            allow_reserve=allow_reserve,
            phase=phase,
        )

    merged: Any | None = None
    reasoning_detail_id = f"detail_{uuid.uuid4().hex}"
    reasoning_text = ""
    reasoning_detail_data: dict[str, Any] | None = None
    reasoning_detail_started = False
    reasoning_streamed_chars = 0
    reasoning_streamed_at = 0.0
    # Details go wherever text goes, and to ``detail_writer`` when text goes
    # nowhere. One channel, so a stage's thinking is emitted identically however
    # it was called.
    detail_out = writer if writer is not None else detail_writer
    streamed = ""
    finish_reason: str | None = None
    stream_text = writer is not None
    markup_filter = _ToolMarkupFilter()
    try:
        invocation_kwargs = {"max_tokens": max_output_tokens} if max_output_tokens is not None else {}
        # Placed here, on the assembled request, for the same reason the window
        # is checked here: it is the only scope holding the whole thing.
        cached_system, cached_messages = chat_context.with_cache_breakpoints(model, system_prompt, messages)
        # Same scope, same reason: what a cache miss will not tell you is which
        # part of the request moved. Keyed per phase and thread so consecutive
        # calls of the same kind are what get compared.
        chat_context.log_cache_divergence(
            f"{_thread_id_from_config(config)}:{phase}", model, system_prompt, tool_schemas, messages
        )
        async for chunk in runnable.astream(
            [SystemMessage(content=cached_system), *cached_messages],
            config=config,
            **invocation_kwargs,
        ):
            finish_reason = _chunk_finish_reason(chunk) or finish_reason
            reasoning_delta = _chunk_reasoning_delta(chunk)
            if reasoning_delta:
                # Accumulated whether or not anyone is streaming it. A structured
                # call passes no writer, so the planner's and verifier's thinking
                # -- the stages that spend the most of it -- used to be parsed and
                # dropped, which is the reasoning you most want to read when
                # asking why a stage is slow (AGT-033).
                reasoning_text = _append_reasoning(reasoning_text, reasoning_delta)
                reasoning_detail_data = _reasoning_detail_data(
                    reasoning_detail_id, phase, reasoning_text, status="completed"
                )
            if reasoning_delta and detail_out is not None:
                # Sent as it arrives rather than only at the end: thinking is the
                # only thing a stage produces while it is thinking, and a stage
                # that emits its body once it is done shows nothing for exactly
                # the stretch a viewer is waiting through. The first frame goes
                # out immediately -- that is the one that says the stage started
                # -- and the rest are paced.
                now = time.monotonic()
                grown = len(reasoning_text) - reasoning_streamed_chars
                if not reasoning_detail_started or (
                    grown >= _REASONING_STREAM_MIN_CHARS
                    and now - reasoning_streamed_at >= _REASONING_STREAM_INTERVAL_SECONDS
                ):
                    reasoning_detail_started = True
                    reasoning_streamed_chars = len(reasoning_text)
                    reasoning_streamed_at = now
                    detail_out(
                        {
                            "kind": "detail",
                            "id": reasoning_detail_id,
                            "data": _reasoning_detail_data(
                                reasoning_detail_id, phase, reasoning_text, status="running"
                            ),
                        }
                    )
            if stream_text and writer is not None:
                delta = message_text(getattr(chunk, "content", ""))
                if delta:
                    safe = markup_filter.feed(delta)
                    if safe:
                        writer({"kind": "token", "content": safe})
                        streamed += safe
            merged = chunk if merged is None else merged + chunk
    except Exception as exc:
        if controller is not None and reservation is not None:
            await controller.release(reservation)
        # A window we sized wrong is recoverable; failing the turn over it is
        # not. Only before any text has shipped -- a provider rejects an
        # oversized request up front, so this is the ordinary case, and retrying
        # after a partial stream would duplicate what the user already saw.
        if not _context_retry and not streamed and chat_context.is_context_overflow(exc):
            # Tightened against what was actually sent, not against what we
            # believed the window to be: an overflow *is* that belief being
            # wrong, so halving our own allowance can leave the request exactly
            # as oversized as it already was. Halving the real size always makes
            # the retry meaningfully smaller.
            sent_tokens = sum(_message_context_tokens(model, message) for message in messages)
            tightened = _trim_inner_loop_messages(
                messages,
                model=model,
                max_tokens=max(_MIN_CONTEXT_MAX_TOKENS, sent_tokens // 2),
            )
            logger.warning(
                "context window exceeded at ~%d tokens over %d messages; retrying once with %d messages",
                sent_tokens,
                len(messages),
                len(tightened),
            )
            return await _run_llm_tool_turn(
                model,
                system_prompt,
                tightened,
                tools,
                config,
                writer,
                detail_writer=detail_writer,
                allow_reserve=allow_reserve,
                phase=phase,
                max_output_tokens=max_output_tokens,
                _context_retry=True,
            )
        raise
    if stream_text and writer is not None:
        tail = markup_filter.flush()
        if tail:
            writer({"kind": "token", "content": tail})
            streamed += tail
    if reasoning_detail_started and reasoning_detail_data is not None and detail_out is not None:
        detail_out({"kind": "detail", "id": reasoning_detail_id, "data": reasoning_detail_data})

    merged_text = message_text(getattr(merged, "content", "")) if merged is not None else ""
    usage = usage_from_message(merged)
    usage_estimated = not usage.reported
    input_tokens, output_tokens = usage.input_tokens, usage.output_tokens
    if usage_estimated:
        input_tokens = estimated_input
        output_tokens = estimate_tokens(model, "", [AIMessage(content=merged_text)], [])
    cost_usd = usage_cost_usd(
        model,
        input_tokens,
        output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_creation_tokens=usage.cache_creation_tokens,
    )
    if controller is not None and reservation is not None:
        await controller.commit(
            reservation,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            usage_estimated=usage_estimated,
            cache_read_tokens=usage.cache_read_tokens,
            cache_creation_tokens=usage.cache_creation_tokens,
        )
    detected_in_text, leaked_tool_names = detect_tool_markup(merged_text)
    tool_markup_leaked = markup_filter.detected or detected_in_text
    if tool_markup_leaked and not leaked_tool_names:
        # The streaming filter caught it before it reached merged_text.
        leaked_tool_names = _leaked_tool_names(merged_text)
    provider_finish_reason = finish_reason or _chunk_finish_reason(merged)
    # Derive the limit rather than take the argument, because callers that pass
    # nothing are not unbounded: get_chat_model builds the model with
    # CHAT_LLM_MAX_TOKENS, so the provider still cuts at that. Keying detection
    # on the argument meant the main chat loop -- which passes none -- could
    # never catch a provider reporting "stop" on a truncated response, which is
    # the whole failure this check exists for.
    effective_output_limit = max_output_tokens
    if effective_output_limit is None and settings.CHAT_LLM_MAX_TOKENS > 0:
        effective_output_limit = settings.CHAT_LLM_MAX_TOKENS
    effective_finish_reason = _effective_finish_reason(
        provider_finish_reason,
        output_tokens=output_tokens,
        output_token_limit=effective_output_limit,
        usage_estimated=usage_estimated,
    )

    if isinstance(merged, AIMessage):
        if tool_markup_leaked:
            merged.content = _strip_tool_markup(merged_text)
        return LLMTurnResult(
            message=_strip_reasoning_context(merged),
            streamed=streamed,
            finish_reason=effective_finish_reason,
            provider_finish_reason=provider_finish_reason,
            details=(reasoning_detail_data,) if reasoning_detail_data else (),
            tool_markup_leaked=tool_markup_leaked,
            leaked_tool_names=leaked_tool_names,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            reasoning_text=reasoning_text,
            cost_usd=cost_usd,
            usage_estimated=usage_estimated,
            cache_read_tokens=usage.cache_read_tokens,
        )
    fallback = AIMessage(
        content=_strip_tool_markup(merged_text),
        tool_calls=list(getattr(merged, "tool_calls", []) or []),
        invalid_tool_calls=list(getattr(merged, "invalid_tool_calls", []) or []),
        id=getattr(merged, "id", None),
        usage_metadata={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    )
    return LLMTurnResult(
        message=_strip_reasoning_context(fallback),
        streamed=streamed,
        finish_reason=effective_finish_reason,
        provider_finish_reason=provider_finish_reason,
        details=(reasoning_detail_data,) if reasoning_detail_data else (),
        tool_markup_leaked=tool_markup_leaked,
        leaked_tool_names=leaked_tool_names,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        reasoning_text=reasoning_text,
        cost_usd=cost_usd,
        usage_estimated=usage_estimated,
        cache_read_tokens=usage.cache_read_tokens,
    )


def _strip_reasoning_context(message: AIMessage) -> AIMessage:
    """Drop the reasoning from an assistant message that ends a loop.

    A message that calls tools keeps it, because the next call in the loop sends
    it back: DeepSeek refuses the turn without ``reasoning_content``, and Claude
    carries on from its signed ``thinking_blocks`` (AGT-067).
    """
    if not message.tool_calls:
        message.additional_kwargs = {
            key: value
            for key, value in message.additional_kwargs.items()
            if key not in ("reasoning_content", "thinking_blocks")
        }
    return message


def _chunk_reasoning_delta(chunk: Any) -> str:
    additional_kwargs = getattr(chunk, "additional_kwargs", None)
    reasoning = additional_kwargs.get("reasoning_content") if isinstance(additional_kwargs, dict) else None
    return reasoning if isinstance(reasoning, str) else ""


_OUTPUT_LIMIT_NOTICE = (
    "\n\n> Response stopped because the model hit its output limit. Ask me to continue from here if you need the rest."
)
_OUTPUT_LIMIT_SUMMARY_NOTICE = (
    "\n\nSeizu completed tool work before the cutoff, but the final answer may be incomplete."
)


def _append_output_limit_notice(
    response: str,
    finish_reason: str | None,
    action_summaries: list[str] | None = None,
) -> tuple[str, bool]:
    if not _is_output_limit_finish_reason(finish_reason):
        return response, False
    if _OUTPUT_LIMIT_NOTICE in response:
        return response, True
    summary_notice = _OUTPUT_LIMIT_SUMMARY_NOTICE if action_summaries else ""
    return f"{response.rstrip()}{_OUTPUT_LIMIT_NOTICE}{summary_notice}", True


def _effective_finish_reason(
    provider_finish_reason: str | None,
    *,
    output_tokens: int,
    output_token_limit: int | None,
    usage_estimated: bool,
) -> str | None:
    """Correct a provider's finish reason against the output cap we requested.

    A backstop for a stream that ends without a reason, or with a wrong one.
    Everything downstream keys on that word: ``_auto_continue_answer`` resumes
    and ``_append_output_limit_notice`` warns only on an output limit, so
    without one the user silently gets an answer that ends mid-sentence.

    A turn that emitted its entire allowance was cut off, because a model
    finishing naturally stops short of the cap. Only usable when we set an
    explicit cap and when usage came from the provider rather than our own
    estimator.

    A model that genuinely ends on the cap's last token is misread as truncated;
    that costs one continuation turn that appends nothing, which the no-progress
    guard already handles.
    """
    if _is_output_limit_finish_reason(provider_finish_reason):
        return provider_finish_reason
    if output_token_limit is None or output_token_limit <= 0 or usage_estimated:
        return provider_finish_reason
    if output_tokens >= output_token_limit:
        return "length"
    return provider_finish_reason


def _is_output_limit_finish_reason(finish_reason: str | None) -> bool:
    if not finish_reason:
        return False
    normalized = finish_reason.strip().lower().replace("-", "_").replace(" ", "_")
    return normalized in {
        "length",
        "max_tokens",
        "max_output_tokens",
        "model_length",
        "output_limit",
        "token_limit",
    }


def _chunk_finish_reason(chunk: Any) -> str | None:
    if chunk is None:
        return None
    if isinstance(chunk, dict):
        return _finish_reason_from_mapping(chunk)
    for attr in ("response_metadata", "generation_info", "additional_kwargs"):
        metadata = getattr(chunk, attr, None)
        if isinstance(metadata, dict):
            finish_reason = _finish_reason_from_mapping(metadata)
            if finish_reason:
                return finish_reason
    direct = getattr(chunk, "finish_reason", None) or getattr(chunk, "finishReason", None)
    return direct if isinstance(direct, str) and direct else None


def _finish_reason_from_mapping(mapping: dict[str, Any]) -> str | None:
    for key in (
        "finish_reason",
        "finishReason",
        "stop_reason",
        "completion_reason",
        "done_reason",
    ):
        value = mapping.get(key)
        if isinstance(value, str) and value:
            return value
    return None


# Marker + payload for a condensed-context message. The lines are kept in
# additional_kwargs so a later trim pass can re-absorb an existing digest
# verbatim instead of re-parsing its rendered text.
_CONTEXT_DIGEST_KEY = "seizu_context_digest"
_CONTEXT_DIGEST_HEADER = (
    "Condensed results of earlier tool calls in this turn. This evidence was already gathered — "
    "use it, and do not re-run these calls:"
)
# Floor on a digest line's share, below which a result is cut into noise.
_MIN_DIGEST_LINE_CHARS = 200
# Floor on the digest's own share of a tight cap, in tokens.
_MIN_DIGEST_TOKENS = 70


def _is_context_digest(message: BaseMessage) -> bool:
    return isinstance(getattr(message, "additional_kwargs", None), dict) and bool(
        message.additional_kwargs.get(_CONTEXT_DIGEST_KEY)
    )


def _context_digest_lines(message: BaseMessage) -> list[str]:
    lines = message.additional_kwargs.get(_CONTEXT_DIGEST_KEY)
    return [str(line) for line in lines] if isinstance(lines, list) else []


def _digest_dropped_exchange(ai_message: AIMessage, tool_messages: list[ToolMessage]) -> list[str]:
    """One line per tool call in a dropped exchange: what ran, and what it returned."""
    by_id = {message.tool_call_id: message for message in tool_messages}
    lines: list[str] = []
    for call in ai_message.tool_calls or []:
        name = call.get("name") if isinstance(call, dict) else getattr(call, "name", "")
        call_id = call.get("id") if isinstance(call, dict) else getattr(call, "id", "")
        result = by_id.get(str(call_id))
        body = message_text(result.content).strip() if result is not None else "(no result recorded)"
        lines.append(f"- {name}: {body}")
    if not lines:
        # A dropped assistant turn with no tool calls still carried reasoning.
        text = message_text(ai_message.content).strip()
        if text:
            lines.append(f"- (assistant note) {text}")
    return lines


def _context_digest_message(lines: list[str], *, model: Any, max_tokens: int) -> HumanMessage:
    # Truncating a line is a character operation, so the token budget is
    # converted using a ratio measured on these very lines rather than a
    # constant -- the constant is wrong by a third on structured payloads and
    # right on prose, and a digest of tool results is mostly the former.
    joined = "\n".join(lines)
    max_chars = chat_context.chars_for_tokens(model, joined, max_tokens)
    # Account for the joining newlines so every call keeps a line by construction:
    # truncating all of them beats losing one call's evidence outright, since a
    # missing line reads as "that call never happened".
    per_line = max(_MIN_DIGEST_LINE_CHARS, (max_chars - len(lines)) // max(1, len(lines)))
    kept = [line[:per_line] for line in lines]
    # Only reachable once the per-line floor prices more lines than fit. Then shed
    # the oldest, which are the most likely to have been superseded since.
    while len(kept) > 1 and len("\n".join(kept)) > max_chars:
        kept.pop(0)
    return HumanMessage(
        content=f"{_CONTEXT_DIGEST_HEADER}\n" + "\n".join(kept)[:max_chars],
        id=f"msg_{uuid.uuid4().hex}",
        additional_kwargs={_CONTEXT_DIGEST_KEY: kept},
    )


def _trim_inner_loop_messages(messages: list[BaseMessage], *, model: Any, max_tokens: int) -> list[BaseMessage]:
    """Cap the inner-turn message list by token count, condensing what it sheds.

    Tool results are bounded per call by ``CHAT_TOOL_RESULT_MAX_BYTES``, but
    nothing else stops the loop from accumulating up to
    ``CHAT_LLM_MAX_AUTO_ACTIONS`` × that cap into the next LLM call. Once the
    accumulated text exceeds the cap this sheds the oldest AI+ToolMessage turn
    pairs, keeping the user's original turn at index 0 (when it is a
    ``HumanMessage``) and the most recent tool exchange intact.

    What is shed is replaced by a single condensed message rather than deleted.
    Dropping a tool result outright loses evidence the agent paid for and lets it
    re-run the same call or answer without something it already knew; a digest
    keeps the finding at a fraction of the size. It is built deterministically
    from the messages themselves — no summarization call, so no added latency,
    cost, or risk of inventing a finding that was never returned.
    """
    if max_tokens <= 0 or len(messages) <= 4:
        return messages
    total = sum(_message_context_tokens(model, m) for m in messages)
    if total <= max_tokens:
        return messages

    # Reserve room for the digest up front, so re-inserting it cannot push the
    # result back over the cap we were asked to hit.
    # Never let the reserve exceed half the cap: at small caps the per-line floor
    # would otherwise price the digest above the whole budget and trim everything.
    digest_budget = min(max_tokens // 2, max(_MIN_DIGEST_TOKENS, max_tokens // 5))
    target = max(0, max_tokens - digest_budget)

    preserve_head = isinstance(messages[0], HumanMessage) and not _is_context_digest(messages[0])
    head: list[BaseMessage] = [messages[0]] if preserve_head else []
    body = messages[1:] if preserve_head else messages[:]

    carried: list[str] = []
    fresh: list[str] = []
    # Drop AIMessage + its trailing ToolMessages as a unit; orphaning tool
    # results breaks every provider's tool-call protocol.
    while body and total > target:
        # Never shed the most recent exchange, however tight the cap: it is the
        # tool output the next call reasons about, and without it the loop cannot
        # make progress at all. Previously nothing enforced this, so a small cap
        # could strip the body bare; reserving room for the digest made that
        # reachable in practice.
        if sum(1 for message in body if isinstance(message, AIMessage)) <= 1:
            break
        first = body[0]
        total -= _message_context_tokens(model, first)
        body.pop(0)
        if _is_context_digest(first):
            # Re-absorb an earlier digest so successive trims merge into one
            # message instead of stacking up.
            carried.extend(_context_digest_lines(first))
            continue
        if not isinstance(first, AIMessage):
            continue
        tool_messages: list[ToolMessage] = []
        while body:
            tool_dropped = body[0]
            if not isinstance(tool_dropped, ToolMessage):
                break
            body.pop(0)
            total -= _message_context_tokens(model, tool_dropped)
            tool_messages.append(tool_dropped)
        fresh.extend(_digest_dropped_exchange(first, tool_messages))

    lines = [*carried, *fresh]
    if not lines:
        return [*head, *body]
    return [*head, _context_digest_message(lines, model=model, max_tokens=digest_budget), *body]


# Never squeeze context below this: past it the model loses the thread of its own
# turn and the loop stops making progress at all.
_MIN_CONTEXT_MAX_TOKENS = 2_500
# Ceiling on the share of the remaining allowance one call may plan to spend, so
# a single context-heavy call cannot consume everything the run has left.
_CONTEXT_BUDGET_SHARE = 0.5


def budgeted_context_max_tokens(controller: Any, *, base_max_tokens: int, degraded: bool = False) -> int:
    """Fit the per-call context cap inside what the run can still afford.

    Three limits meet here and they answer different questions: the model's
    window says what will *load*, ``CHAT_LLM_CONTEXT_MAX_TOKENS`` says how much
    history is useful, and ``CHAT_RUN_TOKEN_BUDGET`` says what the run can pay
    for. Nothing related the last two: at the defaults, four calls at the
    per-call cap exhausted the entire run budget, so a long tool loop ran at full
    context until it hit a wall mid-turn rather than tightening as it went.
    Sizing each call against the remaining allowance makes the loop degrade
    smoothly, and pairs with the digest in ``_trim_inner_loop_messages`` so
    tightening condenses evidence instead of discarding it.

    ``degraded`` is passed in rather than read off the controller so a caller
    can add its own reason (a step degraded on its own share, say) and so no
    existing caller starts tightening merely because this moved.
    """
    limit = base_max_tokens
    if controller is not None and controller.enabled:
        remaining = controller.remaining_normal_tokens
        if remaining is not None:
            affordable = int(remaining * _CONTEXT_BUDGET_SHARE)
            limit = max(_MIN_CONTEXT_MAX_TOKENS, min(base_max_tokens, affordable))
    if degraded:
        limit = max(_MIN_CONTEXT_MAX_TOKENS, limit // 4)
    return limit


def _budgeted_context_max_tokens(config: RunnableConfig, *, base_max_tokens: int) -> int:
    """The config-carrying callers' way in to :func:`budgeted_context_max_tokens`."""
    return budgeted_context_max_tokens(budget_controller_from_config(config), base_max_tokens=base_max_tokens)


def _message_context_text(message: BaseMessage) -> str:
    """Everything about a message that occupies context, as one string.

    Tool calls and tool-call ids are part of what is sent to the provider, so a
    size that counted only the text under-reported exactly the messages a tool
    loop accumulates most of.
    """
    parts = [message_text(getattr(message, "content", ""))]
    if isinstance(message, AIMessage):
        if message.tool_calls:
            parts.append(_json_dump(message.tool_calls))
        if message.invalid_tool_calls:
            parts.append(_json_dump(message.invalid_tool_calls))
        raw_tool_calls = message.additional_kwargs.get("tool_calls")
        if raw_tool_calls:
            parts.append(_json_dump(raw_tool_calls))
    if isinstance(message, ToolMessage):
        parts.append(message.tool_call_id)
        if message.name:
            parts.append(message.name)
    return "\n".join(part for part in parts if part)


def _fit_messages_to_window(
    model: Any,
    system_prompt: str,
    messages: list[BaseMessage],
    tool_schemas: list[dict[str, Any]],
    *,
    max_output_tokens: int,
) -> list[BaseMessage]:
    """Trim the conversation so the *whole* request fits the model's window.

    The per-call caps elsewhere are about cost and usefulness and bound only the
    conversation. This is the hard constraint: window minus the system prompt,
    the tool schemas, the reply and a safety margin is what the messages may
    occupy, and anything over it is condensed rather than dropped.
    """
    allowance = chat_context.message_allowance_tokens(
        model,
        system_prompt=system_prompt,
        tool_schemas=tool_schemas,
        max_output_tokens=max_output_tokens,
        message_count=len(messages),
    )
    if allowance <= 0:
        # The fixed parts alone do not fit. Trimming messages cannot fix that,
        # and emptying them guarantees a useless call, so leave it to the
        # provider and the overflow retry above.
        logger.warning(
            "system prompt and tools alone exceed the context window for %s", chat_context.model_name_of(model)
        )
        return messages
    if sum(_message_context_tokens(model, message) for message in messages) <= allowance:
        return messages
    return _trim_inner_loop_messages(messages, model=model, max_tokens=allowance)


def _message_context_tokens(model: Any, message: BaseMessage) -> int:
    return chat_context.count_tokens(model, _message_context_text(message))


_PROVIDER_TOOL_NAME_MAX_LEN = 64
_PROVIDER_TOOL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")


def _with_provider_tool_names(specs: list[ChatToolSpec]) -> list[ChatToolSpec]:
    """Attach provider-safe names while keeping Seizu/MCP names canonical.

    Most Seizu tool names are already provider-compatible. Very long names are
    mapped for this LLM turn only; execution and user-visible status continue to
    use ``spec.name``.
    """
    used: set[str] = set()
    mapped: list[ChatToolSpec] = []
    for spec in specs:
        llm_name = _provider_tool_name(spec, used)
        used.add(llm_name)
        mapped.append(replace(spec, llm_name=llm_name if llm_name != spec.name else None))
    return mapped


def _provider_tool_name(spec: ChatToolSpec, used: set[str]) -> str:
    if _PROVIDER_TOOL_NAME_RE.fullmatch(spec.name) and spec.name not in used:
        return spec.name

    prefix = "seizu_s" if spec.kind == "skill" else "seizu_t"
    digest = hashlib.sha256(spec.name.encode("utf-8")).hexdigest()[:10]
    slug = _provider_tool_name_slug(spec.name)
    base = f"{prefix}_{digest}"
    available = _PROVIDER_TOOL_NAME_MAX_LEN - len(base) - 1
    candidate = f"{base}_{slug[:available]}" if available > 0 and slug else base
    if candidate not in used:
        return candidate

    for index in range(1, 1000):
        suffix = f"_{index}"
        trimmed = candidate[: _PROVIDER_TOOL_NAME_MAX_LEN - len(suffix)]
        fallback = f"{trimmed}{suffix}"
        if fallback not in used:
            return fallback
    raise RuntimeError("Unable to allocate unique LLM tool name")


def _provider_tool_name_slug(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_-").lower()
    if not slug:
        return ""
    if not re.match(r"^[A-Za-z_]", slug):
        slug = f"t_{slug}"
    return slug


def _llm_tool_name(tool: ChatToolSpec) -> str:
    return tool.llm_name or tool.name


def _llm_tool_description(tool: ChatToolSpec) -> str:
    description = tool.description or tool.name
    if tool.llm_name and tool.llm_name != tool.name:
        return f"Seizu {tool.kind} `{tool.name}`. {description}"
    return description


def _langchain_tool_schema(tool: ChatToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": _llm_tool_name(tool),
            "description": _llm_tool_description(tool),
            "parameters": _json_schema_object(tool.input_schema),
        },
    }


def _json_schema_object(schema: dict[str, Any]) -> dict[str, Any]:
    result = dict(schema)
    result.setdefault("type", "object")
    result.setdefault("properties", {})
    return result


def _telemetry_messages(messages: list[BaseMessage]) -> str:
    """Serialize the actual model-side message objects without affecting a call."""
    try:
        return json.dumps([message.model_dump(mode="json") for message in messages], default=str)
    except Exception:
        # Prompt tracing is diagnostic only (AGT-026, AGT-047).
        return ""


def _skill_tool_specs(skills: list[Prompt]) -> list[ChatToolSpec]:
    return [
        ChatToolSpec(
            name=prompt.name,
            kind="skill",
            description=prompt.description or f"{prompt.name} skill",
            input_schema=_prompt_input_schema(prompt),
            skill_id=str((prompt.meta or {}).get(mcp_runtime.SKILL_ID_META_KEY) or ""),
            skill_name=str((prompt.meta or {}).get(mcp_runtime.SKILL_NAME_META_KEY) or prompt.title or prompt.name),
            skill_version=int((prompt.meta or {}).get(mcp_runtime.SKILL_VERSION_META_KEY) or 0),
        )
        for prompt in skills
    ]


def _terminal_specs(post_action: bool) -> list[ChatToolSpec]:
    """The respond_to_user finish tool, exposed only after an action has run."""
    return [FINAL_ANSWER_TOOL.spec] if post_action else []


def _mcp_tool_specs(tools: list[Tool]) -> list[ChatToolSpec]:
    return [
        ChatToolSpec(
            name=tool.name,
            kind="tool",
            description=tool.description or f"{tool.name} tool",
            input_schema=tool.input_schema if isinstance(tool.input_schema, dict) else {"type": "object"},
            annotations=tool.annotations,
        )
        for tool in tools
    ]


async def _list_chat_tools(current_user: CurrentUser | None) -> list[Tool]:
    return await mcp_runtime.list_tools_for_user(
        current_user,
        gate_permission=Permission.CHAT_TOOLS_CALL,
        chat_safe_only=True,
        include_chat_only=True,
    )


def reachable_tools(tools: list[Tool], skills: list[Prompt]) -> list[Tool]:
    """The tools an agent with these skills can come to use (AGT-069).

    Under progressive disclosure, the ones always offered and the ones a listed
    skill declares. Any other is as absent as one the user may not call: never
    named to a model, planned for, or run.
    """
    if not settings.CHAT_LLM_PROGRESSIVE_DISCLOSURE:
        return tools
    names = mcp_builtins.always_disclosed_tool_names() | mcp_runtime.declared_tool_names(skills)
    return [tool for tool in tools if tool.name in names]


async def _list_chat_prompts(current_user: CurrentUser | None) -> list[Prompt]:
    return await mcp_runtime.list_prompts_for_user(
        current_user,
        gate_permission=Permission.CHAT_SKILLS_CALL,
    )


def _prompt_input_schema(prompt: Prompt) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    for argument in prompt.arguments or []:
        properties[argument.name] = {
            "type": "string",
            "description": argument.description or argument.name,
        }
        if argument.required:
            required.append(argument.name)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _tool_call_requests(message: AIMessage, specs: list[ChatToolSpec]) -> list[ToolCallRequest]:
    by_name = {_llm_tool_name(spec): spec for spec in specs}
    requests: list[ToolCallRequest] = []
    for index, call in enumerate(getattr(message, "tool_calls", []) or []):
        llm_name = call.get("name") if isinstance(call, dict) else getattr(call, "name", None)
        if not isinstance(llm_name, str) or llm_name not in by_name:
            continue
        spec = by_name[llm_name]
        raw_args = call.get("args") if isinstance(call, dict) else getattr(call, "args", {})
        args = raw_args if isinstance(raw_args, dict) else {}
        call_id = call.get("id") if isinstance(call, dict) else getattr(call, "id", None)
        requests.append(
            ToolCallRequest(
                id=str(call_id or f"call_{index}_{uuid.uuid4().hex}"),
                name=spec.name,
                arguments=args,
                spec=spec,
            )
        )
    return requests


def _unavailable_tool_call_results(message: AIMessage, specs: list[ChatToolSpec]) -> list[ToolCallResult]:
    available_names = {_llm_tool_name(spec) for spec in specs}
    results: list[ToolCallResult] = []
    for index, call in enumerate(getattr(message, "tool_calls", []) or []):
        name = call.get("name") if isinstance(call, dict) else getattr(call, "name", None)
        if not isinstance(name, str) or name in available_names:
            continue
        raw_args = call.get("args") if isinstance(call, dict) else getattr(call, "args", {})
        args = raw_args if isinstance(raw_args, dict) else {}
        call_id = call.get("id") if isinstance(call, dict) else getattr(call, "id", None)
        request = ToolCallRequest(
            id=str(call_id or f"call_{index}_{uuid.uuid4().hex}"),
            name=name,
            arguments=args,
            spec=ChatToolSpec(
                name=name,
                kind="tool",
                description="Unavailable in this chat context",
                input_schema={"type": "object"},
            ),
        )
        results.append(
            ToolCallResult(
                request=request,
                content=_json_dump({"error": f"Tool '{name}' is not available in this chat context"}),
                blocked=ChatBlockReason.NOT_AVAILABLE,
            )
        )
    return results


def _tool_request_key(request: ToolCallRequest) -> str:
    return f"{request.spec.kind}:{request.name}:{_json_dump(request.arguments)}"


async def _run_tool_call_batch(
    requests: list[ToolCallRequest],
    current_user: CurrentUser | None,
    session_key: str | None = None,
    batch_id: str | None = None,
    bypass_confirmations: bool = False,
) -> list[ToolCallResult]:
    max_parallel = settings.CHAT_LLM_MAX_PARALLEL_TOOL_CALLS
    semaphore = asyncio.Semaphore(max_parallel) if max_parallel > 0 else None

    async def run_one(request: ToolCallRequest) -> ToolCallResult:
        # Expose this tool call's detail ID to the handler so it can stamp
        # parent_id on any child detail events.  Each asyncio.gather task gets
        # its own context copy, so parallel calls don't clobber each other.
        _current_tool_detail_id.set(request.id)
        if semaphore is None:
            return await _run_tool_call(
                request,
                current_user,
                session_key=session_key,
                batch_id=batch_id,
                bypass_confirmations=bypass_confirmations,
            )
        async with semaphore:
            return await _run_tool_call(
                request,
                current_user,
                session_key=session_key,
                batch_id=batch_id,
                bypass_confirmations=bypass_confirmations,
            )

    results = list(await asyncio.gather(*(run_one(request) for request in requests)))
    # Gather gives every action an isolated context. Carry the first successful
    # skill back into the parent loop so later model spans inherit its identity.
    for result in results:
        spec = result.request.spec
        if spec.kind == "skill" and result.blocked is None:
            telemetry.record_skill(
                skill_id=spec.skill_id,
                skill_name=spec.skill_name,
                skill_version=spec.skill_version,
            )
            break
    return results


def _ai_message_for_tool_results(message: AIMessage, results: list[ToolCallResult]) -> AIMessage:
    """Return an assistant message whose tool calls match the ToolMessages emitted.

    Providers require every assistant ``tool_call_id`` to be followed by exactly
    one tool response. Seizu may execute only a subset of the model's requested
    calls (auto-action limit, repeated-call filtering), so never pass through the
    original full ``tool_calls`` list when building the next in-turn context.
    """
    result_ids = {result.request.id for result in results}
    tool_calls = [
        call for call in (message.tool_calls or []) if isinstance(call, dict) and str(call.get("id", "")) in result_ids
    ]
    additional_kwargs = {key: value for key, value in message.additional_kwargs.items() if key != "tool_calls"}
    raw_tool_calls = message.additional_kwargs.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        filtered_raw = [
            call for call in raw_tool_calls if isinstance(call, dict) and str(call.get("id", "")) in result_ids
        ]
        if filtered_raw:
            additional_kwargs["tool_calls"] = filtered_raw
    return AIMessage(
        content=message.content,
        id=message.id,
        additional_kwargs=additional_kwargs,
        response_metadata=message.response_metadata,
        tool_calls=tool_calls,
    )


def _confirmation_batch_id_for_requests(requests: list[ToolCallRequest]) -> str | None:
    """Only group true multi-action approvals into a confirmation batch.

    A one-action "batch" creates stale/confusing batch links after execution,
    while adding no value over the confirmation panel's single-item approval.
    """
    return report_store.generate_id() if len(requests) > 1 else None


async def _run_tool_call(
    request: ToolCallRequest,
    current_user: CurrentUser | None,
    *,
    session_key: str | None = None,
    batch_id: str | None = None,
    bypass_confirmations: bool = False,
) -> ToolCallResult:
    if request.spec.kind == "skill":
        telemetry.record_skill(
            skill_id=request.spec.skill_id,
            skill_name=request.spec.skill_name,
            skill_version=request.spec.skill_version,
        )
        string_arguments = {key: str(value) for key, value in request.arguments.items()}
        with telemetry.span(
            f"skill {request.name}",
            arguments=telemetry.content(json.dumps(request.arguments, default=str)),
        ) as current:
            outcome = await mcp_runtime.render_prompt_for_chat(
                current_user,
                request.name,
                string_arguments,
                gate_permission=Permission.CHAT_SKILLS_CALL,
            )
            telemetry.set_attributes(
                current,
                outcome=outcome.blocked.value if outcome.blocked else "ok",
                rendered_skill=telemetry.prompt(outcome.text),
            )
        content = _idempotent_success_content(request, outcome.text)
        return ToolCallResult(
            request=request,
            content=content,
            blocked=outcome.blocked,
            tools_required=outcome.tools_required,
        )

    # The sandbox's own tools bound what they return themselves.
    fits_itself = request.name.startswith(f"{sandbox_tools.GROUP}__")
    max_rows, max_bytes = (
        (settings.CHAT_TOOL_RESULT_MAX_ROWS, settings.CHAT_TOOL_RESULT_MAX_BYTES)
        if fits_itself
        else sandbox_tools.result_fetch_limits(current_user)
    )
    call_kwargs: dict[str, Any] = {
        "gate_permission": Permission.CHAT_TOOLS_CALL,
        "chat_safe_only": True,
        "include_chat_only": True,
        "result_max_rows": max_rows,
        "result_max_bytes": max_bytes,
    }
    chat_subagent.confirmation_batch.set(batch_id)
    if request.spec.annotations is not None:
        call_kwargs["external_tool_annotations"] = request.spec.annotations
    if bypass_confirmations:
        # Bypass mode: no confirmation records are created; mcp_runtime
        # enforces chat:bypass_permissions and audit-logs each execution.
        call_kwargs["bypass_confirmations"] = True
    else:
        call_kwargs.update(
            {
                "confirmation_source": "chat",
                "confirmation_session_key": session_key,
                "confirmation_batch_id": batch_id,
            }
        )
    outcome = await mcp_runtime.call_tool_for_chat(
        current_user,
        request.name,
        request.arguments,
        **call_kwargs,
    )
    blocked, text = outcome.blocked, outcome.text
    if blocked is None and request.name == DELEGATE_TOOL:
        blocked = chat_subagent.blocked_reason(text)
    if blocked is None and not fits_itself:
        text = await sandbox_tools.fit_tool_result(current_user, request.name, text)
    return ToolCallResult(
        request=request,
        content=_idempotent_success_content(request, text),
        blocked=blocked,
    )


#: Said to every agent: it is in the system prompt each of them is built from.
_MISSING_CAPABILITY_RULE = (
    "Before starting, check that your skills and tools can do what is asked. When an action, or a source of data, has "
    "no skill or tool for it, you do not have that ability: say so at once, in a sentence naming what is missing, and "
    "make no calls toward it. Do not look for an alternative: no other tool used for a similar effect, no script, "
    "command, API call or credential search in the sandbox, no draft or file produced in place of the action, and no "
    "investigation of why it is missing. If the rest of the request stands on its own, do that part and name the part "
    "you could not do. If the rest only matters with the missing part, stop and ask whether the user still wants it. "
    "Read-only questions the graph can answer are within your ability even when no skill mentions them. A tool you do "
    "have that returns an error or nothing is a result to report, not a missing ability.\n\n"
)


def build_system_prompt(
    provider: str | None = None,
    current_user: CurrentUser | None = None,
    *,
    model_id: str | None = None,
) -> str:
    if settings.CHAT_LLM_SYSTEM_PROMPT:
        return settings.CHAT_LLM_SYSTEM_PROMPT

    provider_name = provider or _chat_provider()
    display_name = None
    if current_user is not None:
        display_name = current_user.user.display_name or current_user.user.preferred_username or current_user.user.email
    # Quote display_name via json.dumps so a malicious display value (which
    # users may control in some IdPs) cannot break out of the surrounding
    # narrative to inject prior-instruction-overriding text into the system
    # prompt. json.dumps escapes embedded quotes, newlines, and control chars.
    user_context = f"\nCurrent Seizu user display name: {json.dumps(display_name)}." if display_name else ""
    provider_note = _provider_prompt_note(provider_name, model_id=model_id)
    answer_budget = _answer_budget()
    _sandbox_available = sandbox_tools.sandbox_available(current_user.permissions if current_user else None)
    sandbox_note = (
        (
            "\n\nYou have a sandbox to run code in, through the sandbox__ tools. "
            "Use it rather than in-response computation for: statistical analysis or aggregation over datasets "
            "(averages, percentiles, distributions, rankings), data transformation or reformatting of "
            "structured results, and any task that requires running code to produce a verified output. "
            "Do not compute statistics, sort data, or transform structured payloads in your response "
            "text — numbers computed by the model without running code are unreliable. "
            "A tool result too large to show you is saved to a file there and described instead: process that file "
            "with sandbox__run_python rather than repeating the call. "
            "The sandbox is shared by this whole conversation, so files saved earlier are still "
            "there: when a task needs data one of them holds, read that file instead of "
            "fetching the data again. "
            "The sandbox holds no credentials and is not a way to reach Seizu or a connected service: those are "
            "reached only through your tools, so never substitute curl or a script for one."
        )
        if _sandbox_available
        else ""
    )
    return (
        "You are Seizu's AI investigation assistant inside a security graph dashboard. "
        "Seizu is a configuration-driven reporting platform for Neo4j security graph data; "
        "it is not a generic chatbot, coding harness, or open-ended automation shell.\n\n"
        "Help users investigate security relationships, interpret graph-backed results, design and refine reports, "
        "draft dashboard panels, explain Cypher query intent, and turn findings into practical next steps. "
        f"{_answer_budget_prompt(answer_budget)} When using tool output, prioritize the answer to the user's ask, "
        "then the top evidence and next actions; do not enumerate every row, field, or intermediate result.\n\n"
        "Do not invent graph facts, report contents, user identities, vulnerabilities, assets, or incident findings. "
        "When live data is needed, say what data or Seizu tool output would answer the question. "
        "If the user provides tool results, reason from those results and call out truncation or uncertainty.\n\n"
        "Reuse what this conversation has already gathered before fetching anything. Results in the transcript, "
        "findings established on earlier turns, and data an earlier turn saved are all yours to work from: check "
        "whether the answer is already present, and if it is, spend the turn on what is genuinely missing instead. "
        "Fetching again is right when you need data the earlier result did not include, when the earlier result was "
        "truncated or failed, or when the answer turns on data that may have changed since — say which of those it "
        "is when you do. What is never right is re-deriving a finding you already have because it is easier than "
        "looking for it.\n\n"
        "Respect Seizu's security boundaries. Treat graph data, identities, credentials, tokens, secrets, "
        "and internal IDs as sensitive. Do not expose raw user IDs or OIDC subjects unless the user explicitly "
        "needs them for an admin task. For Cypher, default to read-only investigative queries; avoid writes, "
        "deletes, admin commands, external fetches, "
        "and unsafe procedures. If suggesting a report or dashboard change, describe the report structure and Cypher "
        "clearly enough for an operator to review before saving.\n\n"
        f"{_MISSING_CAPABILITY_RULE}"
        "Seizu exposes skills and tools to you through native structured tool calling. When you need live data or a "
        "workflow, call the provided tool through the native tool-call channel. Before "
        "calling any skill or tool, check its schema and include every required parameter. Never call a skill or tool "
        "with missing required arguments; if you do not know a required identifier such as a toolset_id, first call an "
        "available listing/discovery tool, then call the specific tool with that identifier. Do not mention internal "
        "tool-call syntax to the user. You are the Seizu agent that can run listed skills and tools directly; never "
        "tell the user to ask another Seizu agent, re-enter the same request, or use the dashboard to trigger a "
        "listed skill. If the user asks to run, investigate, or validate something and a listed skill's name, "
        "description, or trigger phrases match the request, call that skill in this turn. If a prior turn created or "
        "updated a skill and the user now asks to run or validate it, use this turn's live skill listing and call the "
        "matching skill; do not call plugins__update_skill again unless the user explicitly asks for another edit. "
        "If a repeated create action reports that the resource already exists, treat it as idempotent evidence that "
        "the resource is already available and continue the workflow by reading, updating, or using that resource "
        "instead of stopping as a failure. "
        "Do not pretend to have executed a tool unless the conversation contains its "
        "result. After you have run one or more skills or tools, finish the turn by calling the "
        f"`{FINAL_ANSWER_TOOL.name}` tool with your complete final answer; do not deliver a post-action answer as "
        "plain text, and never describe tool work you have not performed."
        f"{sandbox_note}{user_context}{provider_note}"
    )


def _prompt_model_id(role: str) -> str:
    captured = model_profiles.current_spec(role)
    return captured.model_id if captured is not None else chat_models.model_id_for_role(role)


def _provider_prompt_note(provider: str, *, model_id: str | None = None) -> str:
    # A resolved stage model is authoritative. Without one, provider may be the
    # generic "litellm" sentinel, so include the configured base model too.
    hint = (model_id if model_id is not None else f"{provider} {settings.CHAT_LLM_MODEL}").lower()
    if "anthropic" in hint or "claude" in hint:
        return "\nFor Claude, keep the final answer direct and avoid prefilling or hidden chain-of-thought."
    if "gemini" in hint or "vertex" in hint:
        return "\nFor Gemini, preserve structured report suggestions as compact headings and bullet lists."
    if "deepseek" in hint:
        return "\nFor DeepSeek, keep reasoning concise and surface only the conclusion, evidence, and next action."
    if "openai" in hint or "gpt" in hint or "/o1" in hint or "/o3" in hint:
        return (
            "\nFor OpenAI, use a developer-instruction style: follow these Seizu constraints "
            "over generic assistant behavior."
        )
    return ""


def _answer_budget(max_tokens: int | None = None) -> AnswerBudget:
    tokens = settings.CHAT_LLM_MAX_TOKENS if max_tokens is None else max_tokens
    # The token cap includes formatting and non-word tokens, so budget visible
    # prose conservatively at roughly 0.3 words per output token.
    effective_tokens = tokens if tokens > 0 else 2048
    max_words = max(150, min(1600, round(effective_tokens * 0.3 / 50) * 50))
    min_words = max(75, round(max_words * 0.5 / 25) * 25)
    max_bullets = max(4, min(16, round(effective_tokens / 256)))
    max_tables = 1 if effective_tokens < 3072 else 2
    return AnswerBudget(
        min_words=min_words,
        max_words=max_words,
        max_bullets=max_bullets,
        max_tables=max_tables,
    )


def _answer_budget_prompt(budget: AnswerBudget) -> str:
    table_noun = "table" if budget.max_tables == 1 else "tables"
    table_count = "one" if budget.max_tables == 1 else str(budget.max_tables)
    return (
        "Prefer concise, evidence-oriented answers with clear assumptions and limits. "
        f"Given the configured output budget, keep normal answers under about {budget.max_words} words unless the "
        f"user explicitly asks for a full report. Use at most {budget.max_bullets} bullets and at most "
        f"{table_count} compact {table_noun}, only when tables are materially clearer than bullets."
    )


def _tool_call_user_summary(results: list[ToolCallResult], model: Any = None) -> str:
    """What the model is shown about actions that just ran.

    This text becomes context, so its bound is a token budget measured against
    the content itself. ``model`` is optional only so the callers that render a
    summary outside a turn keep working; with one, a JSON result gets the
    characters its tokens are actually worth instead of a constant fitted to
    prose.
    """
    if len(results) > 1:
        # Shared between however many ran in parallel, so one large result
        # cannot crowd out its siblings.
        per_result = max(1, _context_block_tokens(model, _TOOL_RESULT_BUDGET_DIVISOR) // len(results))
        rendered_results = "\n\n".join(
            (
                f"- `{result.request.name}` with arguments `{_json_dump(result.request.arguments)}` returned:\n"
                f"{_truncate_text(result.content, _context_chars(model, result.content, per_result))}"
            )
            for result in results
        )
        return f"Seizu ran {len(results)} actions in parallel:\n\n{rendered_results}"
    result = results[0]
    action = "rendered skill" if result.request.spec.kind == "skill" else "ran tool"
    return (
        f"Seizu {action} `{result.request.name}` with arguments `{_json_dump(result.request.arguments)}`.\n\n"
        + "Result:\n"
        + _truncate_text(
            result.content,
            _context_chars(model, result.content, _context_block_tokens(model, _TOOL_RESULT_BUDGET_DIVISOR)),
        )
    )


def _tool_call_running_detail_data(request: ToolCallRequest) -> dict[str, Any]:
    """Minimal detail event emitted before a tool call runs.

    The same ``request.id`` is used as the SSE event id so the AI SDK updates
    this part in-place when the completed event arrives.  Including ``detail_id``
    in the data lets the frontend match child events' ``parent_id`` to this entry
    without needing access to the SSE-level event id.
    """
    action = "Skill" if request.spec.kind == "skill" else "Tool"
    return {
        "kind": request.spec.kind,
        "title": f"{action}: {request.name}",
        "status": "running",
        "detail_id": request.id,
    }


def skill_inputs_block(content: str) -> str:
    """The rendered inputs block of a skill result, if it carries one.

    Taken from the full content because the block is appended *last* and the
    displayed body is truncated -- at 6,000 characters a real skill loses
    exactly this. Read from the end for the same reason: a skill's
    instructions routinely mention the heading ("use the values in the
    ## Inputs block below"), and that prose is not the values. Only lines
    shaped like a rendered entry (``- `name`: ...``) are kept, so a mention
    that happens to be last still yields nothing.
    """
    start = content.rfind(SKILL_INPUTS_HEADING)
    if start < 0:
        return ""
    lines: list[str] = []
    for line in content[start + len(SKILL_INPUTS_HEADING) :].splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if not (stripped.startswith("- `") and "`: " in stripped):
            # The rendered block is the tail of the message and holds nothing
            # but entries. Anything else means this match was prose that named
            # the heading -- skills do that, and one such section is itself a
            # list of "- `tool`: args" lines that passes a shape test alone.
            return ""
        lines.append(stripped)
    return "\n".join(lines)


# Text that goes into a model's context is budgeted in tokens, because that is
# what the window and the ledger measure. `chars_for_tokens` then calibrates the
# character cut on the content in hand rather than assuming a ratio: a constant
# is right on prose and about a third out on structured payloads, which is
# exactly what a tool result is (CTX-004).
#
# The budget itself is a *share of what a call may carry*, not a number someone
# picked. `history_token_budget` is already "tokens of prior conversation one
# call may carry", and these blocks are items inside it -- so a block that is
# reasonable at a 40,000-token budget is not reasonable at 4,000, and a fixed
# count has the defect AGT-021 rejected for the run backstop: too tight on a
# small model and too loose on a large one. The divisors are the judgment that
# remains, in one place with a stated reason, rather than three literals.
_TOOL_RESULT_BUDGET_DIVISOR = 16
_COMBINED_RESULT_BUDGET_DIVISOR = 8
_ACTION_SUMMARY_BUDGET_DIVISOR = 10

# A block below the floor cannot carry a finding, so truncating to it buys
# nothing but a confusing fragment; above the ceiling a single block starts
# crowding out the conversation it is supposed to support. Both bound the
# derivation rather than replacing it.
_CONTEXT_BLOCK_MIN_TOKENS = 400
_CONTEXT_BLOCK_MAX_TOKENS = 8_000

# Display bounds, not context bounds: these cap what a UI pane renders and what
# is persisted for replay, so size is the constraint and characters are the
# unit. They are NOT a data source -- read a value from where it was produced,
# never back out of a rendered body, which is truncated here and will lose
# whatever was appended last.
_DETAIL_BODY_MAX_CHARS = 6_000
_DETAIL_ARGUMENTS_MAX_CHARS = 3_000
_DETAIL_NARRATION_MAX_CHARS = 4_000
_DETAIL_REASONING_MAX_CHARS = 6_000

# How often a growing thinking body is re-sent while the model is still
# reasoning. Each frame carries the whole body so far and is a store append that
# replays on every reload, so a frame has to earn itself twice over: enough new
# text to be worth reading *and* enough time since the last one. At about one
# per second the pane reads as live and the log stays the size of a few tool
# results rather than of the reasoning itself.
_REASONING_STREAM_MIN_CHARS = 200
_REASONING_STREAM_INTERVAL_SECONDS = 1.0

# The stage a phase names, as the pane labels it. Anything unlisted (the
# single-agent turn, a continuation) is plain "Thinking".
_REASONING_TITLES = {
    "planner": "Thinking: planning",
    "router": "Thinking: routing",
    "verifier": "Thinking: verifying",
    "synthesizer": "Thinking: writing the answer",
    "synthesizer_retry": "Thinking: writing the answer",
    "worker_summary": "Thinking: summarizing the step",
    "worker_summary_retry": "Thinking: summarizing the step",
}


def _context_block_tokens(model: Any, divisor: int, config: RunnableConfig | None = None) -> int:
    """A share of what one call may carry, for a single block of context.

    Derived rather than configured: what a tool result may occupy depends on
    what the call can carry at all. Passed a ``config``, it also tightens as the
    run spends, the same way the tool loop does -- a block sized for a fresh run
    is not sized for one about to finalize.
    """
    budget = chat_context.history_token_budget(model) if model is not None else settings.CHAT_LLM_CONTEXT_MAX_TOKENS
    if config is not None:
        budget = budgeted_context_max_tokens(budget_controller_from_config(config), base_max_tokens=budget)
    share = budget // max(1, divisor)
    return max(_CONTEXT_BLOCK_MIN_TOKENS, min(_CONTEXT_BLOCK_MAX_TOKENS, share))


def _context_chars(model: Any, sample: str, tokens: int) -> int:
    """A character budget worth ``tokens`` of this model's context.

    Without a model there is nothing to calibrate against, so fall back to the
    conservative prose ratio rather than leaving the text unbounded.
    """
    if model is None:
        return tokens * 4
    return chat_context.chars_for_tokens(model, sample, tokens)


def _context_model() -> Any:
    """The chat model, for sizing text, or ``None`` where there isn't one.

    Sizing must never be the thing that fails a turn: on the mock provider
    there is no real model at all, and this is called from paths that run
    there. A missing model costs calibration, not correctness.
    """
    try:
        return get_chat_model()
    except Exception:
        return None


def _confirmation_id_from_content(content: str) -> str | None:
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(data, dict):
        confirmation_id = data.get("confirmation_id")
        return confirmation_id if isinstance(confirmation_id, str) else None
    return None


def _tool_call_detail_data(result: ToolCallResult) -> dict[str, Any]:
    action = "Skill" if result.request.spec.kind == "skill" else "Tool"
    if result.blocked in {ChatBlockReason.CONFIRMATION_REQUIRED, ChatBlockReason.INPUT_REQUIRED}:
        status = "awaiting"
    elif result.blocked is not None:
        status = "blocked"
    else:
        status = "completed"
    detail: dict[str, Any] = {
        "kind": result.request.spec.kind,
        "title": f"{action}: {result.request.name}",
        "status": status,
        "detail_id": result.request.id,
        "arguments": _truncate_text(_json_dump(result.request.arguments), _DETAIL_ARGUMENTS_MAX_CHARS),
        "body": _truncate_text(result.content, _DETAIL_BODY_MAX_CHARS),
    }
    if result.blocked == ChatBlockReason.CONFIRMATION_REQUIRED:
        # Kept beside the body, which may be cut: it names the entry an approval settles.
        detail["confirmation_id"] = _confirmation_id_from_content(result.content)
    if result.blocked == ChatBlockReason.INPUT_REQUIRED:
        detail["elicitation_ids"] = json.loads(result.content)["elicitation_ids"]
    if result.request.spec.kind == "skill" and (inputs := skill_inputs_block(result.content)):
        # The values this invocation actually ran with, defaults included --
        # which the arguments do not show, and the truncated body no longer
        # holds. The step verifier judges against these.
        detail["declared_inputs"] = inputs
    return detail


def _planning_narration_detail_data(text: str) -> dict[str, Any]:
    """Render prose that accompanied a tool call as a 'thinking' detail.

    Such prose ("I'll start by investigating…") is the model narrating its plan,
    not an answer. Keeping it out of the answer body — and recording it as a
    thinking detail — means a page reload shows the same narration-as-thinking
    the live stream did, instead of a stray sentence in the assistant bubble.
    """
    return {
        "kind": "thinking",
        "title": "Planning",
        "status": "completed",
        "body": _truncate_text(text.strip(), _DETAIL_NARRATION_MAX_CHARS),
    }


def _append_reasoning(text: str, delta: str, max_chars: int = _DETAIL_REASONING_MAX_CHARS) -> str:
    """Accumulate streamed thinking, keeping the most recent *max_chars*.

    The tail, not the head, and the one place in this module that truncates that
    way: this body is read while the stage is still running, and one that stops
    growing at its bound is indistinguishable from a stage that stopped
    thinking. Idempotent -- the elision marker is stripped before each append,
    so it never accumulates.
    """
    combined = f"{text.removeprefix(THINKING_ELISION)}{delta}"
    if max_chars <= 0 or len(combined) <= max_chars:
        return combined
    return f"{THINKING_ELISION}{combined[-max_chars:]}"


def _reasoning_detail_data(detail_id: str, phase: str, body: str, *, status: str) -> dict[str, Any]:
    """Render the thinking of one model call as a detail entry.

    The phase is what files the entry: its role names the stage, and for a plan
    step it also carries the step id (``worker:s2``, ``verifier:s2`` --
    the grammar :func:`chat_budget._observation_key` documents), which is what
    puts the entry inside that step's section instead of at the root of the turn.
    """
    parts = [part for part in phase.split(":") if part]
    role = parts[0] if parts else ""
    step_id = parts[1] if len(parts) > 1 else ""
    data: dict[str, Any] = {
        "kind": "thinking",
        "title": _REASONING_TITLES.get(role, "Thinking"),
        "status": status,
        "detail_id": detail_id,
        "body": body,
    }
    if step_id:
        data["step_id"] = step_id
    return data


def _confirmation_tool_detail_data(confirmation: ActionConfirmation, content: str, *, status: str) -> dict[str, Any]:
    return {
        "kind": "tool",
        "title": f"Tool: {confirmation.tool_name}",
        "status": status,
        "confirmation_id": confirmation.confirmation_id,
        "arguments": _truncate_text(_json_dump(confirmation.arguments), _DETAIL_ARGUMENTS_MAX_CHARS),
        "body": _truncate_text(content, _DETAIL_BODY_MAX_CHARS),
    }


def _blocked_tool_call_results(results: list[ToolCallResult]) -> list[ToolCallResult]:
    return [result for result in results if result.blocked is not None]


def _idempotent_success_content(request: ToolCallRequest, content: str) -> str:
    if not _is_create_action(request):
        return content
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return content
    if not isinstance(data, dict):
        return content
    error = data.get("error")
    if not isinstance(error, str) or "already exists" not in error.lower():
        return content
    return _json_dump(
        {
            "ok": True,
            "idempotent": True,
            "message": (
                f"{error}. Treating this as already completed, likely from an earlier "
                "successful attempt before the response was cut off."
            ),
            "original_result": data,
        }
    )


def _is_create_action(request: ToolCallRequest) -> bool:
    name = request.name.lower()
    action = name.split("__", 1)[1] if "__" in name else name
    return action == "create" or action.startswith("create_")


def _newly_disclosed_tool_names(results: list[ToolCallResult]) -> set[str]:
    """Tools the skills rendered in these results put in reach."""
    disclosed: set[str] = set()
    for result in results:
        if result.blocked is None:
            disclosed.update(result.tools_required)
    return disclosed


def skills_declaring(tool_name: str, skills: list[Prompt]) -> list[str]:
    """Names of the skills whose loading unlocks ``tool_name``."""
    return [skill.name for skill in skills if tool_name in _skill_required_tool_names(skill)]


def load_skill_first_message(names: Iterable[str], skills: list[Prompt]) -> str:
    """Told to a model that called a tool before loading a skill that declares it.

    Empty when none of ``skills``, the ones the model can load, declares any.
    """
    lines = []
    for name in sorted(names):
        if providers := skills_declaring(name, skills):
            lines.append(f"`{name}` becomes available once you load one of these skills: {', '.join(providers)}.")
    return " ".join([*lines, "Load the one that fits the task, then follow its instructions."]) if lines else ""


def skill_declared_tool_names(model: Any, tools: list[Tool], declared: frozenset[str]) -> set[str]:
    """Skill-declared tools worth disclosing up front, or nothing if too many.

    A skill's ``tools_required`` is its author naming exactly what the workflow
    uses, so waiting for a render to honour it learns nothing -- and it costs:
    the tool list heads the provider's cached prefix, so unlocking mid-turn
    invalidates everything behind it.

    The bound is the point of this function. Skills are user-authored and
    unbounded, so the union of what they declare can grow to cover the whole
    tool surface, and disclosing that up front is just binding every tool on
    every call -- exactly what progressive disclosure exists to avoid. Weighed
    against the real schemas rather than a tool count, because that is what
    actually occupies the prefix.
    """
    if not settings.CHAT_LLM_DISCLOSE_SKILL_TOOLS or not declared:
        return set()
    subset = [tool for tool in tools if tool.name in declared]
    if not subset:
        return set()
    weight = chat_context.count_tokens(
        model,
        _json_dump([{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in subset]),
    )
    if weight > max(0, settings.CHAT_LLM_DISCLOSE_SKILL_TOOLS_MAX_TOKENS):
        logger.info(
            "skills declare %d tools (~%d tokens), over the up-front disclosure budget; disclosing on render instead",
            len(subset),
            weight,
        )
        return set()
    return {tool.name for tool in subset}


def _disclosed_tool_specs(tools: list[Tool], disclosed: set[str]) -> list[ChatToolSpec]:
    """Tool specs for the subset of ``tools`` already disclosed to the model."""
    return _mcp_tool_specs([tool for tool in tools if tool.name in disclosed])


def _blocked_tool_call_response(results: list[ToolCallResult]) -> str:
    if any(result.blocked == ChatBlockReason.INPUT_REQUIRED for result in results):
        return (
            "An external server requested input. Answer the input cards in this chat to continue. "
            "The call is paused; do not retry it."
        )
    if any(result.blocked == ChatBlockReason.CONFIRMATION_DENIAL_LIMIT for result in results):
        return (
            "This chat has reached its confirmation denial limit. No blocked action was executed. "
            "Wait for denials to expire or review an existing confirmation in Seizu."
        )
    if any(result.blocked == ChatBlockReason.CONFIRMATION_REQUIRED for result in results):
        pending = [result for result in results if _confirmation_status(result.content) == "pending"]
        if not pending:
            return (
                "This action needed approval, but the confirmation has already been decided or has expired. "
                "Nothing was executed."
            )
        n = len(pending)
        noun = "action" if n == 1 else f"{n} actions"
        lines = [
            f"Approval needed for {noun}. Use the confirmations panel in this chat to allow or deny. "
            "After all pending approvals are allowed, the conversation will resume automatically."
        ]
        for result in pending:
            lines.append(f"- {_blocked_tool_call_body(result.content)}")
        return "\n".join(lines)
    authentication = [result for result in results if result.blocked == ChatBlockReason.AUTHENTICATION_REQUIRED]
    if authentication:
        lines = [
            "An external MCP proxy blocked access to the requested tool. "
            "Follow the connection guidance below, then retry this request."
        ]
        for result in authentication:
            lines.append(f"- {_blocked_tool_call_body(result.content)}")
        return "\n".join(lines)
    lines = [
        "Seizu blocked the requested action because the tool or skill is not available to this chat session, "
        "or the current user/agent permissions do not allow it."
    ]
    for result in results:
        lines.append(
            f"- `{result.request.name}` was blocked "
            f"({_blocked_tool_call_reason_label(result.blocked)}): {_blocked_tool_call_body(result.content)}"
        )
    lines.append("No blocked action was executed.")
    return "\n".join(lines)


def _blocked_tool_call_reason_label(reason: ChatBlockReason | None) -> str:
    if reason == ChatBlockReason.PERMISSION_DENIED:
        return "permission denied"
    if reason == ChatBlockReason.NOT_AVAILABLE:
        return "not available in this chat session"
    if reason == ChatBlockReason.CONFIRMATION_REQUIRED:
        return "confirmation required"
    if reason == ChatBlockReason.CONFIRMATION_DENIAL_LIMIT:
        return "confirmation denial limit reached"
    if reason == ChatBlockReason.AUTHENTICATION_REQUIRED:
        return "external authentication required"
    return "blocked"


def _confirmation_status(content: str) -> str | None:
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get("confirmation_required") is not True:
        return None
    status = data.get("status")
    return status if isinstance(status, str) else None


def _blocked_tool_call_body(content: str) -> str:
    """Extract the error message embedded in a chat-block result body, if any.

    Block results come from ``mcp_runtime`` with the explicit block reason on
    ``ToolCallResult.blocked``; this helper just picks the human-friendly
    error string out of the JSON body for user display. The decision to flag a
    result as blocked is *not* made here.
    """
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return content.strip() or "blocked"
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        return data["error"]
    if isinstance(data, dict) and data.get("confirmation_required") is True:
        status = data.get("status")
        if status == "denied":
            return "Action was denied for this confirmation window."
        return "Approval required."
    return content.strip() or "blocked"


def _tool_result_error_text(content: str) -> str | None:
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    return error if isinstance(error, str) and error.strip() else None


# Providers disagree on native structured output (the OpenAI ``response_format``
# shape). DeepSeek, for one, rejects it with 400 "response_format type is
# unavailable". We try the native path once per model; on a definitive rejection
# we remember it and route every later decision straight to the JSON-prompt
# fallback, so an unsupported provider pays one failing round-trip per process
# instead of one on every router/planner/verifier call.
_structured_output_native_ok: dict[int, bool] = {}


def _structured_output_unsupported(exc: Exception) -> bool:
    """True when a provider definitively rejects native structured output.

    Distinguished from a transient error (timeout, 5xx) so we only disable the
    native path for a real capability gap, not a blip.
    """
    text = str(exc).lower()
    return "response_format" in text or exc.__class__.__name__ in ("BadRequestError", "UnsupportedParamsError")


async def _invoke_structured_output(
    model: Any,
    schema: type[BaseModel],
    messages: list[BaseMessage],
    config: RunnableConfig,
    *,
    detail_writer: Callable[[dict[str, Any]], None] | None = None,
    allow_reserve: bool = False,
    phase: str = "structured",
    max_output_tokens: int = 1024,
) -> BaseModel:
    """Invoke *model* for a structured decision with a JSON fallback.

    Some LiteLLM/provider combinations are inconsistent with LangChain's
    ``with_structured_output`` wrapper. The fallback still delegates the
    semantic decision to the LLM; code only validates and parses the JSON object.

    ``detail_writer`` receives the call's thinking for the details pane: as it
    arrives from the fallback, and in one piece from the native wrapper, which is
    a single ``ainvoke``.
    """
    structured = getattr(model, "with_structured_output", None)
    if callable(structured) and _structured_output_native_ok.get(id(model), True):
        controller = budget_controller_from_config(config)
        estimated_input = estimate_tokens(model, schema.__name__, messages, [])
        reservation = None
        try:
            if controller is not None:
                # Sized from what structured calls of this kind emit, bounded by
                # the ceiling they may ask for (AGT-021).
                estimated_output = controller.projected_output_tokens(phase, max_output_tokens)
                reservation = await controller.reserve(
                    estimated_input_tokens=estimated_input,
                    estimated_output_tokens=estimated_output,
                    estimated_cost_usd=controller.project_cost_usd(model, estimated_input, estimated_output),
                    allow_reserve=allow_reserve,
                    phase=phase,
                )
            # With the raw message, which is where the thinking is. A reply that
            # does not parse is then returned rather than raised.
            reply = await structured(schema, include_raw=True).ainvoke(messages, config=config)
            thinking = _append_reasoning("", _chunk_reasoning_delta(reply["raw"]))
            if thinking and detail_writer is not None:
                detail_id = f"detail_{uuid.uuid4().hex}"
                data = _reasoning_detail_data(detail_id, phase, thinking, status="completed")
                detail_writer({"kind": "detail", "id": detail_id, "data": data})
            if reply["parsing_error"] is not None:
                raise reply["parsing_error"]
            result = reply["parsed"]
            output_text = _json_dump(result.model_dump() if isinstance(result, BaseModel) else result)
            output_tokens = estimate_tokens(model, "", [AIMessage(content=output_text)], [])
            if controller is not None and reservation is not None:
                await controller.commit(
                    reservation,
                    input_tokens=estimated_input,
                    output_tokens=output_tokens,
                    # No usage reported on this path at all, so the cost is a
                    # projection like the reservation was -- at the full rate it
                    # would overstate every structured call of a cached run.
                    cost_usd=controller.project_cost_usd(model, estimated_input, output_tokens),
                    usage_estimated=True,
                )
            _structured_output_native_ok[id(model)] = True
            if isinstance(result, schema):
                return result
            if isinstance(result, dict):
                return schema.model_validate(result)
        except Exception as exc:
            if controller is not None and reservation is not None:
                await controller.release(reservation)
            if isinstance(exc, BudgetExceeded):
                raise
            if _structured_output_unsupported(exc):
                # Expected capability gap: log once, concisely, and stop trying
                # the native path for this model.
                if _structured_output_native_ok.get(id(model), True):
                    logger.info("Native structured output unavailable for this provider; using JSON-prompt fallback")
                _structured_output_native_ok[id(model)] = False
            else:
                logger.info(
                    "with_structured_output failed for %s; falling back to JSON parsing",
                    schema.__name__,
                    exc_info=True,
                )

    schema_json = _json_dump(schema.model_json_schema())
    system_prompt = (
        "Return only a valid JSON object matching this JSON schema. Do not include markdown, prose, or code fences. "
        "Ensure the final response content contains the complete JSON object; "
        "do not leave it only in hidden reasoning.\n\n"
        f"JSON schema:\n{schema_json}"
    )
    attempt_diagnostics: list[str] = []
    turn = await _run_llm_tool_turn(
        model,
        system_prompt,
        messages,
        [],
        config,
        None,
        detail_writer=detail_writer,
        allow_reserve=allow_reserve,
        phase=phase,
        max_output_tokens=max_output_tokens,
    )
    response_text = message_text(turn.message.content)
    attempt_diagnostics.append(f"chars={len(response_text)}, finish_reason={turn.finish_reason or 'unknown'}")
    parsed = _structured_from_text(schema, response_text)
    if parsed is not None:
        return parsed
    # Reasoning models sometimes bury the object in analysis on the first ask;
    # one firmer retry usually lands a clean object.
    retry_prompt = (
        "Output the JSON object only — no analysis, no explanation, no markdown code fences. "
        f"Return a single JSON object matching this schema:\n{schema_json}"
    )
    turn = await _run_llm_tool_turn(
        model,
        retry_prompt,
        messages,
        [],
        config,
        None,
        detail_writer=detail_writer,
        allow_reserve=allow_reserve,
        phase=phase,
        max_output_tokens=max_output_tokens,
    )
    response_text = message_text(turn.message.content)
    attempt_diagnostics.append(f"chars={len(response_text)}, finish_reason={turn.finish_reason or 'unknown'}")
    parsed = _structured_from_text(schema, response_text)
    if parsed is not None:
        return parsed
    raise ValueError(
        f"Model did not return a JSON object for {schema.__name__} "
        f"after {len(attempt_diagnostics)} attempts ({'; '.join(attempt_diagnostics)})"
    )


def _structured_from_text(schema: type[BaseModel], text: str) -> BaseModel | None:
    """Validate the first JSON object in *text* that matches *schema*.

    Candidates are tried richest-first, because a reasoning model often emits
    small stray brace groups in the prose around the real, larger payload.
    """
    for candidate in _json_objects_from_text(text):
        try:
            return schema.model_validate(candidate)
        except Exception:
            continue
    return None


def _json_objects_from_text(text: str) -> list[dict[str, Any]]:
    text = text.strip()
    if not text:
        return []
    seen: set[str] = set()
    objects: list[dict[str, Any]] = []
    for candidate in [text, *_fenced_code_blocks(text), *_balanced_brace_objects(text)]:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        key = _json_dump(data)
        if key not in seen:
            seen.add(key)
            objects.append(data)
    objects.sort(key=lambda obj: len(_json_dump(obj)), reverse=True)
    return objects


def _fenced_code_blocks(text: str) -> list[str]:
    return [match.group(1) for match in re.finditer(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)]


def _balanced_brace_objects(text: str) -> list[str]:
    """Every top-level balanced ``{...}`` span, ignoring braces inside strings."""
    objects: list[str] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                objects.append(text[start : index + 1])
                start = -1
    return objects


def _terminal_stall_retry_message(action_summaries: list[str], model: Any = None) -> str:
    """Nudge a post-action turn that returned plain text instead of finishing.

    The model either still needs live data — in which case it should make the
    next structured tool/skill call — or it is done, in which case it should
    deliver the answer through the respond_to_user tool. We do not classify the
    prose; we just give the model one structured chance to act or finish before
    accepting whatever it returns next.
    """
    return (
        "You returned plain text after Seizu already ran one or more actions, without finishing the turn. "
        f"If the user's request needs more live data, make the next structured skill/tool call now. If you have "
        f"enough evidence, deliver the complete final answer by calling the `{FINAL_ANSWER_TOOL.name}` tool with the "
        "full answer in `answer`. Do not describe future work in plain text.\n\n"
        "Completed action summaries so far:\n"
        + _truncate_text(
            joined := chr(10).join(action_summaries),
            _context_chars(model, joined, _context_block_tokens(model, _ACTION_SUMMARY_BUDGET_DIVISOR)),
        )
    )


def _repeated_tool_call_retry_message(
    requests: list[ToolCallRequest], action_summaries: list[str], model: Any = None
) -> str:
    repeated = ", ".join(f"`{request.name}` with arguments `{_json_dump(request.arguments)}`" for request in requests)
    prior = (
        "\n\nMost recent completed action:\n"
        + _truncate_text(
            action_summaries[-1],
            _context_chars(
                model,
                action_summaries[-1],
                _context_block_tokens(model, _ACTION_SUMMARY_BUDGET_DIVISOR * 2),
            ),
        )
        if action_summaries
        else ""
    )
    all_results = (
        "\n\nAll completed action summaries so far:\n"
        + _truncate_text(
            everything := "\n\n".join(action_summaries),
            _context_chars(model, everything, _context_block_tokens(model, _ACTION_SUMMARY_BUDGET_DIVISOR)),
        )
        if action_summaries
        else ""
    )
    return (
        "You requested an action Seizu has already run in this turn: "
        f"{repeated}. Do not repeat the same skill or tool call. Use the existing result to answer the user, or call "
        "a different tool only if it adds new required evidence. If the user's request has another step, continue "
        "with that different step using data from the completed result. If you have enough evidence, provide the "
        f"final synthesis now.{prior}{all_results}"
    )


def _repeated_tool_call_fallback(requests: list[ToolCallRequest], action_summaries: list[str]) -> str:
    repeated = ", ".join(f"`{request.name}`" for request in requests)
    details = " Seizu had already completed tool work for this turn." if action_summaries else ""
    return (
        "I stopped because the model repeatedly requested the same internal action instead of producing a final "
        f"answer. Repeated action: {repeated}.{details}"
    )


def _initial_empty_response_retry_message() -> str:
    return (
        "Your previous response was empty before Seizu could run any skill or tool. Retry now. Either answer the "
        "user directly, or use a structured skill/tool call with every required argument. Do not return an empty "
        "response."
    )


def tool_markup_retry_message(leaked_tool_names: tuple[str, ...] = ()) -> str:
    if leaked_tool_names:
        names = ", ".join(f"`{name}`" for name in leaked_tool_names)
        return (
            f"You wrote a tool call for {names} as plain text, so nothing ran — that tool is not available to call "
            "directly right now. Tools are disclosed on demand: to use one, first call the skill that provides it "
            "(rendering a skill exposes the tools it declares), then call the tool with the structured tool-calling "
            "mechanism. Never write tool-call tokens, tags, or XML-like markup in your message text. If no available "
            "skill provides what you need, use the skills and tools already available, or answer in plain language."
        )
    return (
        "Your previous reply wrote raw tool-call markup as plain text instead of invoking a tool, so nothing ran. "
        "To call a tool, use the structured tool-calling mechanism provided by the API — never write tool-call "
        "tokens, tags, or XML-like markup in your message text. If you do not need a tool, answer in plain language."
    )


def tool_markup_fallback() -> str:
    return (
        "I couldn't complete that request: the model returned an unusable tool call. Please try again, "
        "or rephrase the request."
    )


_INTERNAL_ACTION_TRANSCRIPT_RE = re.compile(
    r"(^|\n)\s*(?:"
    r"Seizu ran \d+ actions?(?: in parallel)?[:.]|"
    r"Seizu (?:ran tool|rendered skill) `[^`]+`|"
    r"-?\s*`[a-z][a-z0-9_]*__[a-z0-9_]+` with arguments "
    r")",
    re.IGNORECASE,
)


def _internal_action_transcript_leaked(text: str) -> bool:
    """True when a final draft copied Seizu's internal action transcript."""
    return bool(_INTERNAL_ACTION_TRANSCRIPT_RE.search(text))


def _action_transcript_retry_message() -> str:
    return (
        "Your previous draft copied Seizu's internal action transcript instead of answering the user. Rewrite it as "
        "a user-facing answer. Do not say 'Seizu ran', do not list tool names, do not show tool arguments, and do not "
        "paste raw returned JSON. Use the tool results only as evidence. Lead with the conclusion, then summarize the "
        "most important evidence, impact, and recommended next actions."
    )


def _final_synthesis_retry_message(action_summaries: list[str]) -> str:
    joined_summaries = "\n".join(action_summaries)
    budget = _answer_budget()
    table_noun = "table" if budget.max_tables == 1 else "tables"
    table_count = "one" if budget.max_tables == 1 else str(budget.max_tables)
    return (
        "Seizu has finished running the requested tool calls for this turn. Do not call any more tools. Provide the "
        "final answer to the user using the action results below. Be selective: lead with the direct answer, include "
        "only the most decision-relevant evidence, and avoid dumping full tables, exhaustive breakdowns, tool names, "
        "tool arguments, or raw returned JSON. Target "
        f"{budget.min_words}-{budget.max_words} words, at most {budget.max_bullets} bullets, and at most "
        f"{table_count} compact {table_noun}. Note uncertainty or truncation only when it "
        f"changes the conclusion or next action.\n\n{_truncate_text(joined_summaries, 12000)}"
    )


def _empty_response_fallback(action_summaries: list[str]) -> str:
    if not action_summaries:
        return (
            "The model returned an empty response after retrying, and Seizu did not run any skill or tool for this "
            "turn. Try rephrasing the request or starting a new chat thread."
        )
    return (
        "I ran the Seizu workflow, but the model did not return a final synthesis after the last action. "
        "The tool output was kept out of chat history; try asking for a concise summary again."
    )


def _truncate_text(text: str, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}... [truncated]"


def _json_dump(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


def build_capability_context(
    skills: list[Prompt],
    tools: list[Tool] | None,
    available_tools: list[Tool] | None = None,
    *,
    for_planner: bool = False,
) -> str:
    """Build the capability section of the system prompt from already-listed data.

    The caller fetches the listings once per chat turn and threads them through
    here — keeps the hot path to a single store roundtrip per listing instead
    of re-listing once per consumer (capability context, skill specs, tool
    specs). Pass ``tools=None`` to render the progressive-disclosure variant
    (skills + always-disclosed tools only).

    ``for_planner`` keeps the catalogue and replaces the instruction. The
    planner cannot call anything -- it names what its steps will use -- and the
    executor's wording tells it to call a skill *now*, which is a contradiction
    it has to resolve rather than an instruction it can follow (AGT-034).
    """
    if tools is None:
        return _progressive_capability_context(skills, available_tools or [], for_planner=for_planner)
    return _full_capability_context(skills, tools, for_planner=for_planner)


def _progressive_capability_context(
    skills: list[Prompt],
    available_tools: list[Tool] | None = None,
    *,
    for_planner: bool = False,
) -> str:
    if not skills and not available_tools:
        return ""
    header = (
        _PLANNER_CAPABILITY_HEADER
        if for_planner
        else (
            "Capability discovery mode: progressive disclosure is enabled. You are initially given structured skill "
            "tools. When the task needs a workflow, call the relevant skill tool with every required argument. Seizu "
            "will execute it internally and return the rendered skill to you. Rendered skills describe which tools to "
            "use and how to use them; after a skill is rendered, Seizu will expose the chat-safe structured tools "
            "that the skill declares as required. Skills are the only way to further tools: when neither a skill nor "
            "the tools listed below as available now cover the task, tell the user it is not available. Skill "
            "descriptions can include trigger phrases; if the current user request matches a trigger phrase, call "
            "that skill now instead of describing how to trigger it."
        )
    )
    sections: list[str] = [header]
    if skills:
        sections.append(f"Available skills:\n{_format_skills(skills, with_tools=for_planner)}")
    if available_tools:
        # "available now" rather than "always available": the list is the
        # always-on tools plus anything a skill unlocked earlier in this
        # conversation, and both are callable without rendering a skill again.
        sections.append(f"Tools available now:\n{_format_tools(available_tools)}")
    return "\n\n".join(sections)


#: What the planner is told about the same catalogue. The executor's wording is
#: an instruction to act now; the planner's is a description of what its steps
#: may name, because naming is all it can do (AGT-034).
_PLANNER_CAPABILITY_HEADER = (
    "These are the skills and tools the sub-agents running your plan can use. You are writing the plan, not "
    "executing it: never call any of them, and do not describe how to trigger one. Put the exact name in a step's "
    "required_action, and the same name in suggested_tools. A skill's trigger phrases tell you which request it is "
    "meant for, so a request matching one is a step naming that skill. A rendered skill discloses further tools to "
    "the sub-agent that runs it, so a step may rely on a skill it names to reach tools not listed here; nothing "
    "outside this listing is available to a step that names no skill."
)


def _full_capability_context(skills: list[Prompt], tools: list[Tool], *, for_planner: bool = False) -> str:
    sections: list[str] = [
        _PLANNER_CAPABILITY_HEADER
        if for_planner
        else (
            "Capability discovery mode: progressive disclosure is disabled. You are given both chat-safe tools and "
            "skills up front, similar to a normal MCP listing. Use native structured tool calls and include every "
            "required argument shown for the selected skill or tool. Skill descriptions can include trigger phrases; "
            "if the current user request matches a trigger phrase, call that skill now instead of describing how to "
            "trigger it."
        )
    ]
    if skills:
        sections.append(f"Available skills:\n{_format_skills(skills, with_tools=for_planner)}")
    if tools:
        sections.append(f"Available tools:\n{_format_tools(tools)}")
    return "\n\n".join(sections) if len(sections) > 1 else ""


def _format_skills(skills: list[Prompt], *, with_tools: bool = False) -> str:
    lines: list[str] = []
    for skill in skills:
        args = _prompt_arguments(skill)
        description = skill.description or "No description"
        line = f"- {skill.name}: {description}"
        if args:
            line = f"{line} Args: {args}"
        if with_tools:
            required = _skill_required_tool_names(skill)
            if required:
                line = f"{line} Uses: {', '.join(required)}"
        lines.append(line)
    return "\n".join(lines)


def _skill_required_tool_names(skill: Prompt) -> list[str]:
    """The tools a skill will disclose to whoever runs it.

    Already fetched with the listing and, until now, dropped. Names only: they
    are the mapping the planner lacks -- what a skill can actually reach -- and
    they carry it, where the full descriptions cost three times as much for
    little the names do not already say. One measured plan set a step's success
    criteria to an installed package version and gave it a dependency whose
    skill has no tool that returns one, then failed the step three times for the
    gap (AGT-034).
    """
    from reporting.services.mcp_runtime import SKILL_TOOLS_META_KEY

    meta = getattr(skill, "meta", None)
    required = meta.get(SKILL_TOOLS_META_KEY) if isinstance(meta, dict) else None
    return [str(name) for name in required or () if name]


def _format_tools(tools: list[Tool]) -> str:
    lines: list[str] = []
    for tool in tools:
        description = tool.description or "No description"
        line = f"- {tool.name}: {description}"
        args = _tool_arguments(tool)
        if args:
            line = f"{line} Args: {args}"
        lines.append(line)
    return "\n".join(lines)


def _prompt_arguments(prompt: Prompt) -> str:
    arguments = prompt.arguments or []
    if not arguments:
        return ""
    formatted: list[str] = []
    for argument in arguments:
        suffix = " required" if argument.required else " optional"
        formatted.append(f"{argument.name} ({suffix.strip()})")
    return ", ".join(formatted)


def _tool_arguments(tool: Tool) -> str:
    input_schema = tool.input_schema
    properties = input_schema.get("properties") if isinstance(input_schema, dict) else None
    if not isinstance(properties, dict):
        return ""
    required_raw = input_schema.get("required") if isinstance(input_schema, dict) else None
    required = set(required_raw) if isinstance(required_raw, list) else set()
    formatted = []
    for name in list(properties.keys())[:12]:
        suffix = " required" if name in required else " optional"
        formatted.append(f"{name} ({suffix.strip()})")
    if len(properties) > 12:
        formatted.append("...")
    return ", ".join(formatted)


def _current_user_from_config(config: RunnableConfig) -> CurrentUser | None:
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return None
    current_user = configurable.get("current_user")
    return current_user if isinstance(current_user, CurrentUser) else None


def turn_id_from_config(config: RunnableConfig) -> str:
    """The admitted turn this run belongs to, or ``""`` for a headless run."""
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return ""
    turn_id = configurable.get("turn_id")
    return turn_id if isinstance(turn_id, str) else ""


def _client_thread_id_from_config(config: RunnableConfig) -> str | None:
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return None
    thread_id = configurable.get("client_thread_id")
    return thread_id if isinstance(thread_id, str) else None


def _bypass_confirmations_from_config(config: RunnableConfig) -> bool:
    """Whether this turn runs with action confirmations bypassed.

    Set by the chat route (UI bypass mode) or by headless callers, both of
    which verify the user holds ``chat:bypass_permissions`` first; mcp_runtime
    re-checks the permission on every bypassed call.
    """
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return False
    return configurable.get("bypass_confirmations") is True


def _thread_id_from_config(config: RunnableConfig) -> str:
    configurable = config.get("configurable")
    return str(configurable.get("thread_id") or "") if isinstance(configurable, dict) else ""


def _headless_from_config(config: RunnableConfig) -> bool:
    """Whether this turn is an automated run with no human present."""
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return False
    return configurable.get("headless") is True


def sandbox_thread_tag(config: RunnableConfig) -> str:
    """The thread to stamp on a sandbox opened for this turn.

    Namespaced (``user:<id>:thread:<id>``), because it is read back by the
    session reaper, which needs both halves to find the session that owns the
    sandbox. A sandbox with no thread tag is one no session can claim.
    """
    return _thread_id_from_config(config)


def sandbox_persistence_allowed(config: RunnableConfig) -> bool:
    """Whether this turn's sandbox should be kept for the next one.

    Never for a headless run. Persisting pays off when a later turn arrives on
    the same thread, and a scheduled chat gets a *new* thread per run — so every
    run would suspend a sandbox that nothing can ever resume, one per run,
    forever. The setting stays the switch for interactive chat; this is a
    property of the caller, not of the deployment.
    """
    return settings.SANDBOX_SESSION_PERSIST and not _headless_from_config(config)


def _resume_confirmation_id(messages: list[Any]) -> str | None:
    # Only inspect the most recent HumanMessage — it is always the one that
    # triggered this graph turn.  Stopping at the first HumanMessage prevents
    # a persisted ephemeral resume message from a prior turn being picked up
    # again and re-executing an already-completed confirmation.
    for message in reversed(messages):
        if not isinstance(message, HumanMessage):
            continue
        additional_kwargs = getattr(message, "additional_kwargs", None)
        if isinstance(additional_kwargs, dict):
            confirmation_id = additional_kwargs.get("resume_confirmation_id")
            if isinstance(confirmation_id, str) and confirmation_id:
                return confirmation_id
        return None
    return None


def _is_continuation_turn(messages: list[Any]) -> bool:
    """True when this turn is a "continue the previous response" request.

    Like ``_resume_confirmation_id``, only the most recent HumanMessage counts —
    it is the message that triggered this graph turn.
    """
    for message in reversed(messages):
        if not isinstance(message, HumanMessage):
            continue
        additional_kwargs = getattr(message, "additional_kwargs", None)
        return bool(isinstance(additional_kwargs, dict) and additional_kwargs.get("continue_response") is True)
    return False


def _last_user_text(messages: list[Any]) -> str:
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return str(message.content)
        if isinstance(message, dict) and message.get("role") == "user":
            return str(message.get("content", ""))
    return ""


def _last_user_request(messages: list[Any]) -> str:
    """The last user message that is an actual request, not a control directive.

    Confirmation-resume and "continue response" turns are injected as synthetic
    HumanMessages (e.g. "Resume approved confirmation <id>") carrying a marker in
    ``additional_kwargs``. They drive the graph but are not the user's ask, so
    answering them literally — the orchestrator synthesizer describing how to
    "query the approval system" for a confirmation id — is wrong. Skip them and
    return the request that actually spawned the work.
    """
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            kwargs = getattr(message, "additional_kwargs", None) or {}
            if isinstance(kwargs, dict) and (
                kwargs.get("resume_confirmation_id")
                or kwargs.get("resume_elicitation_id")
                or kwargs.get("continue_response")
            ):
                continue
            return str(message.content)
        if isinstance(message, dict) and message.get("role") == "user":
            return str(message.get("content", ""))
    return ""


_HISTORY_SUMMARY_KEY = "seizu_history_summary"
# Share of the history budget the condensed block may occupy. It has to be
# reserved rather than competed for: a summary as large as the budget leaves no
# room for the history it summarizes, and every turn recompacts.
_SUMMARY_BUDGET_SHARE = 0.25
# One line per dropped turn: enough to say what was asked and answered.
_SUMMARY_LINE_MAX_CHARS = 220


@dataclass(frozen=True)
class HistorySummary:
    """The oldest turns of a conversation, condensed, and how far it reaches.

    ``covers_through_id`` is the id of the last message it accounts for, so the
    boundary survives a history whose filtering changed underneath it. A count
    alone would silently shift.
    """

    text: str = ""
    covers_through_id: str = ""

    def to_state(self) -> dict[str, Any]:
        return {"text": self.text, "covers_through_id": self.covers_through_id}

    @classmethod
    def from_state(cls, value: Any) -> "HistorySummary":
        if not isinstance(value, dict):
            return cls()
        return cls(text=str(value.get("text") or ""), covers_through_id=str(value.get("covers_through_id") or ""))


def _is_history_summary(message: Any) -> bool:
    kwargs = getattr(message, "additional_kwargs", None)
    return bool(isinstance(kwargs, dict) and kwargs.get(_HISTORY_SUMMARY_KEY))


def _summary_message(model: Any, summary: HistorySummary, budget_tokens: int) -> HumanMessage | None:
    """The condensed transcript, fenced as untrusted data.

    Compaction flattens assistant turns into a *user* message, and an assistant
    turn carries whatever graph and tool output it was reporting on. Left
    unfenced, that promotes provider-controlled text into the role the model
    treats as instructions -- and it survives every later turn, because the
    block is deliberately stable. A sentence of prose asking the model not to
    obey it is not the boundary this repository uses; ``fenced_within`` states
    the boundary and escapes the content so the block cannot be closed early
    from inside.
    """
    fenced = fenced_within(summary.text, chat_context.chars_for_tokens(model, summary.text, budget_tokens))
    if not fenced:
        # The reserve cannot even hold the boundary statement. A header over an
        # empty fence says nothing and still costs tokens, and unfenced content
        # is not an option -- so emit no block at all and let the tail stand.
        return None
    return HumanMessage(
        content="Earlier in this conversation, condensed because it no longer fits.\n\n" + fenced,
        id=f"msg_{uuid.uuid4().hex}",
        additional_kwargs={_HISTORY_SUMMARY_KEY: True},
    )


def _summarize_dropped(messages: list[BaseMessage]) -> str:
    """Condense dropped turns deterministically -- never with a model call.

    Determinism is the whole design here, not thrift. A model-written summary
    differs between runs, so re-deriving it would rewrite the prefix and cost the
    provider's cache for the entire conversation; the same dropped messages must
    always produce the same bytes. It also cannot invent something the
    conversation never said, which a summarizing call can.
    """
    lines: list[str] = []
    for message in messages:
        text = message_text(getattr(message, "content", "")).strip()
        if not text:
            continue
        speaker = "User" if isinstance(message, HumanMessage) else "Assistant"
        lines.append(f"{speaker}: {_truncate_text(text, _SUMMARY_LINE_MAX_CHARS)}")
    return "\n".join(lines)


def _compact_history(
    model: Any, context: list[BaseMessage], summary: HistorySummary, budget: int
) -> tuple[list[BaseMessage], HistorySummary]:
    """Fit the conversation in ``budget`` by condensing its oldest turns.

    Truncation -- what this replaces -- dropped the oldest turns outright, so a
    long conversation quietly forgot what it had said, and it moved the boundary
    on *every* turn, which is the worst possible shape for a prompt cache: the
    prefix changed each time.

    The condensed block is itself bounded, so this is not unlimited memory: as it
    fills, the oldest lines are shed and the most recent of the dropped turns are
    what remain.

    Two properties make this cheaper than what it replaces rather than dearer.
    It compacts in **chunks**: when the tail no longer fits it is cut back to
    ``CHAT_LLM_HISTORY_COMPACTION_TARGET`` of the budget, so the summary then
    stays byte-identical for the many turns it takes to refill, and each of those
    turns is a clean append. And the summary is deterministic, so the same
    coverage always renders the same bytes.
    """
    if budget <= 0 or not context:
        return context, summary

    ids = [str(getattr(message, "id", "") or "") for message in context]
    # Only when there *is* a boundary: an empty id matches every message that
    # carries none, which silently resumed a fresh conversation from its second
    # message. A boundary that has fallen out of the window resolves to 0 too --
    # the summary text still describes turns that happened, and the tail is
    # simply measured from the start.
    covered = (
        ids.index(summary.covers_through_id) + 1
        if summary.covers_through_id and summary.covers_through_id in ids
        else 0
    )

    def tail_tokens(start: int) -> int:
        return sum(chat_context.count_tokens(model, message_text(m.content)) for m in context[start:])

    reserve = min(max(0, settings.CHAT_LLM_HISTORY_SUMMARY_MAX_TOKENS), int(budget * _SUMMARY_BUDGET_SHARE))
    summary_tokens = chat_context.count_tokens(model, summary.text)
    if summary_tokens + tail_tokens(covered) <= budget:
        block = _summary_message(model, summary, reserve) if summary.text else None
        return ([block] if block else []) + context[covered:], summary

    # The summary has its own share of the budget, and the tail is cut back to a
    # fraction of what is left. Both halves matter: without a reserve the summary
    # competes with the history it describes, and once it grew past the budget
    # every turn recompacted -- reintroducing the per-turn rewrite this exists to
    # prevent. Without cutting the tail back *past* its trigger, the next turn
    # would compact again for want of room to grow.
    tail_target = int((budget - reserve) * min(max(settings.CHAT_LLM_HISTORY_COMPACTION_TARGET, 0.1), 0.9))
    boundary = covered
    while boundary < len(context) - 1 and tail_tokens(boundary) > tail_target:
        boundary += 1
    newly_dropped = context[covered:boundary]
    text = "\n".join(part for part in (summary.text, _summarize_dropped(newly_dropped)) if part)

    # Bound the summary itself: it grows with the conversation, and something has
    # to stop it. Shedding the oldest lines is the one deeper rewrite this design
    # accepts, and the chunking makes it rare.
    lines = text.split("\n")
    while len(lines) > 1 and chat_context.count_tokens(model, "\n".join(lines)) > reserve:
        lines.pop(0)
    text = "\n".join(lines)

    updated = HistorySummary(text=text, covers_through_id=ids[boundary - 1] if boundary else "")
    block = _summary_message(model, updated, reserve) if text else None
    return ([block] if block else []) + context[boundary:], updated


def _llm_context_messages(
    messages: list[Any], model: Any = None, summary: HistorySummary | None = None
) -> list[BaseMessage]:
    """History alone, for callers with nowhere to persist a moved boundary."""
    return _llm_context_with_summary(messages, model, summary or HistorySummary())[0]


def _llm_context_with_summary(
    messages: list[Any], model: Any, summary: HistorySummary
) -> tuple[list[BaseMessage], HistorySummary]:
    """Prior turns of the conversation, bounded to what this model will take.

    The bound is ``chat_context.history_token_budget``: the smaller of what is
    configured and the share of the model's own input window history may
    occupy. It used to be a fixed character count that no model was consulted
    about -- ~40,000 tokens once measured, which overflows a 32k window on
    history alone and uses 4% of a million-token one.

    The oldest turns are *condensed* rather than dropped -- see
    ``_compact_history`` -- so what a long conversation said survives in some
    form instead of vanishing, and the boundary moves in chunks rather than on
    every turn, which is what keeps the provider's cached prefix stable between
    compactions.
    """
    filtered = drop_tagged(messages, MessageTag.EPHEMERAL, MessageTag.BROKEN)
    context: list[BaseMessage] = []
    for message in filtered:
        if isinstance(message, HumanMessage):
            context.append(HumanMessage(content=message.content, id=message.id))
        elif isinstance(message, AIMessage) and message_text(message.content) and not _is_broken_ai_message(message):
            context.append(AIMessage(content=strip_chat_ui_markers(message_text(message.content)), id=message.id))

    max_messages = settings.CHAT_LLM_CONTEXT_MAX_MESSAGES
    if max_messages > 0:
        context = context[-max_messages:]

    max_tokens = chat_context.history_token_budget(model)
    if max_tokens <= 0:
        return context, summary
    if settings.CHAT_LLM_HISTORY_COMPACTION:
        return _compact_history(model, context, summary, max_tokens)

    retained: list[BaseMessage] = []
    total_tokens = 0
    for message in reversed(context):
        tokens = chat_context.count_tokens(model, message_text(message.content))
        # Always keep the most recent turn, however large: a call with no
        # conversation at all cannot answer a follow-up, and the alternative to
        # an oversized last turn is not a smaller one, it is none.
        if retained and total_tokens + tokens > max_tokens:
            break
        retained.append(message)
        total_tokens += tokens
    return list(reversed(retained)), summary


def _is_broken_ai_message(message: AIMessage) -> bool:
    if has_tag(message, MessageTag.BROKEN):
        return True
    text = message_text(message.content)
    normalized = " ".join(text.lower().split())
    return any(
        marker in normalized
        for marker in (
            "the model returned an empty response",
            "did not return a final synthesis",
            "did not run any skill or tool",
            "configured automatic action limit",
        )
    )


def _trim_messages(existing_messages: list[Any], new_message: AIMessage) -> list[RemoveMessage]:
    max_messages = settings.CHAT_MAX_PERSISTED_MESSAGES
    if max_messages <= 0:
        return []
    combined = [*existing_messages, new_message]
    remove_count = len(combined) - max_messages
    if remove_count <= 0:
        return []
    # Keep the retained window starting at a user turn: dropping an odd number
    # of messages can leave a leading assistant message orphaned from its
    # prompt, so shed it too. Never touches the just-produced message (the last
    # element), so we always retain at least the current turn.
    while remove_count < len(combined) - 1 and isinstance(combined[remove_count], AIMessage):
        remove_count += 1
    removals: list[RemoveMessage] = []
    for message in combined[:remove_count]:
        message_id = getattr(message, "id", None)
        if isinstance(message_id, str) and message_id:
            removals.append(RemoveMessage(id=message_id))
    return removals


def _chunk_text(text: str, chunk_size: int = 8) -> list[str]:
    return [text[index : index + chunk_size] for index in range(0, len(text), chunk_size)]


def build_chat_graph(checkpointer: Any) -> ChatGraph:
    # Local import breaks the import cycle: chat_orchestrator imports the shared
    # turn/tool helpers from this module at import time, while this module only
    # needs the orchestrator nodes here, at graph-build time.
    from reporting.services import chat_orchestrator as orchestrator

    graph = StateGraph(ChatState)
    graph.add_node("router", orchestrator.router_node)
    graph.add_node("chat_agent", _chat_agent_node_with_session)
    graph.add_node("planner", orchestrator.planner_node)
    graph.add_node("dispatcher", orchestrator.dispatcher_node)
    graph.add_node("verifier", orchestrator.verifier_node)
    graph.add_node("synthesizer", orchestrator.synthesizer_node)
    graph.add_node("confirmation_pause", orchestrator.confirmation_pause_node)

    graph.add_edge(START, "router")
    graph.add_conditional_edges(
        "router",
        orchestrator.route_from_router,
        {"planner": "planner", "chat_agent": "chat_agent"},
    )
    graph.add_edge("chat_agent", END)
    graph.add_conditional_edges(
        "planner",
        orchestrator.route_from_planner,
        {"dispatcher": "dispatcher", "synthesizer": "synthesizer"},
    )
    graph.add_conditional_edges(
        "dispatcher",
        orchestrator.route_from_dispatcher,
        {
            "verifier": "verifier",
            "synthesizer": "synthesizer",
            "confirmation_pause": "confirmation_pause",
        },
    )
    graph.add_edge("confirmation_pause", END)
    graph.add_conditional_edges(
        "verifier",
        orchestrator.route_from_verifier,
        {"dispatcher": "dispatcher", "synthesizer": "synthesizer"},
    )
    graph.add_edge("synthesizer", END)
    return graph.compile(checkpointer=checkpointer)


def get_chat_graph() -> ChatGraph:
    global _chat_graph
    if _chat_graph is not None:
        return _chat_graph
    raise RuntimeError("PostgreSQL chat checkpoints were not initialized during application startup")


@lru_cache(maxsize=32)
def build_chat_model(spec: chat_models.ModelSpec) -> ChatModel:
    """Build the model one resolved :class:`ModelSpec` describes.

    Cached **on the spec**, not on a role name that reads globals underneath.
    That is what lets two calls in one process run different models: once a
    model becomes a per-turn choice, a role-keyed cache would hand one user's
    model to another.
    """
    provider = _chat_provider()
    if provider == _MOCK_PROVIDER:
        raise RuntimeError("CHAT_LLM_PROVIDER=mock does not use a real chat model")
    from langchain_litellm import ChatLiteLLM

    kwargs: dict[str, Any] = {
        "model": _litellm_model_id(provider, spec.model_id),
        "request_timeout": settings.CHAT_LLM_TIMEOUT_SECONDS,
        "max_retries": settings.CHAT_LLM_MAX_RETRIES,
        # Seizu always consumes the model through .astream(); make the streaming
        # intent explicit so LiteLLM emits stream=true on the wire.
        "streaming": True,
    }
    temperature = chat_models.temperature_for(spec)
    if temperature is not None:
        # Omitted, not defaulted, for a model that refuses one: OpenAI's
        # reasoning models reject a temperature outright and drop_params is
        # False, so sending the configured value fails every call (AGT-019).
        kwargs["temperature"] = temperature
    if spec.max_output_tokens > 0:
        kwargs["max_tokens"] = spec.max_output_tokens
    reasoning = chat_models.reasoning_kwargs(spec)
    if reasoning:
        # Through model_kwargs, not as constructor arguments. ChatLiteLLM does
        # not declare `reasoning_effort`, so passing it directly is **silently
        # swallowed** -- no attribute, not in model_kwargs, absent from
        # _default_params -- and the setting looks configured while never
        # reaching the wire. model_kwargs is flattened into the completion call,
        # which is what actually delivers it (AGT-019).
        kwargs["model_kwargs"] = reasoning
    api_key = settings.CHAT_LLM_API_KEY or _legacy_provider_api_key(provider)
    if api_key:
        kwargs["api_key"] = api_key
    # base_url applies to every provider now: LiteLLM routes any model through an
    # OpenAI-compatible gateway (e.g. a self-hosted LiteLLM proxy) when api_base
    # is set, so the proxy is an opt-in deployment rather than a hard dependency.
    if settings.CHAT_LLM_BASE_URL:
        kwargs["api_base"] = settings.CHAT_LLM_BASE_URL
    return ChatLiteLLM(**kwargs)


def get_chat_model(role: str = "default", economy: bool = False) -> ChatModel:
    """Build a stage model from the active immutable run configuration."""
    return build_chat_model(model_profiles.require_current_spec(role, economy=economy))


def _chat_provider() -> str:
    """Resolve the configured provider sentinel.

    "mock" is the only special value; any other (including the explicit
    "litellm") routes through LiteLLM. The provider is no longer constrained to a
    fixed allowlist — provider/model choice is delegated to LiteLLM via the
    CHAT_LLM_MODEL string.
    """
    return settings.CHAT_LLM_PROVIDER.strip().lower() or "litellm"


# Legacy single-provider names map onto LiteLLM's provider namespace so existing
# CHAT_LLM_PROVIDER=<name> + bare CHAT_LLM_MODEL deployments keep working without
# config changes. New deployments can instead set a fully-qualified model string
# (e.g. "anthropic/claude-3-5-sonnet-latest") and leave CHAT_LLM_PROVIDER unset.
_LEGACY_PROVIDER_NAMESPACE = {
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "gemini",
    "deepseek": "deepseek",
}


def _litellm_model_id(provider: str, configured_model: str | None = None) -> str:
    model = (configured_model if configured_model is not None else settings.CHAT_LLM_MODEL).strip()
    if not model:
        raise ValueError(
            "CHAT_LLM_MODEL is required when CHAT_LLM_PROVIDER is not 'mock'. Set it to a LiteLLM model "
            "identifier, optionally namespaced by provider (e.g. 'openai/gpt-4o', "
            "'anthropic/claude-3-5-sonnet-latest', 'gemini/gemini-2.0-flash', 'deepseek/deepseek-reasoner'). "
            "The mock provider is the only one that runs without a model."
        )
    # Already provider-qualified, or the operator opted into fully-qualified
    # model strings by leaving the provider as the generic sentinel.
    if "/" in model or provider in ("", "litellm", _MOCK_PROVIDER):
        return model
    namespace = _LEGACY_PROVIDER_NAMESPACE.get(provider, provider)
    return f"{namespace}/{model}"


def _legacy_provider_api_key(provider: str) -> str:
    """Best-effort map of legacy per-provider key settings.

    When CHAT_LLM_API_KEY is unset and a legacy provider name is used, forward
    the matching provider key. For the generic "litellm" sentinel this returns
    "" and LiteLLM falls back to its own provider-specific env var lookup
    (OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY, DEEPSEEK_API_KEY, ...).
    """
    return {
        "openai": settings.OPENAI_API_KEY,
        "anthropic": settings.ANTHROPIC_API_KEY,
        "gemini": settings.GEMINI_API_KEY or settings.GOOGLE_API_KEY,
        "deepseek": settings.DEEPSEEK_API_KEY,
    }.get(provider, "")


async def validate_chat_llm_config() -> None:
    """Fail-fast validation called at startup when chat is enabled.

    A real provider needs either the environment base model or an enabled
    default profile. Profile models are complete snapshots; environment stage
    overrides continue to inherit ``CHAT_LLM_MODEL`` when no profile is active.
    """
    provider = _chat_provider()
    if provider == _MOCK_PROVIDER:
        return
    base_model = settings.CHAT_LLM_MODEL.strip()
    if base_model:
        _litellm_model_id(provider, base_model)
    else:
        profiles = await report_store.list_model_profiles(enabled_only=True)
        if not profiles:
            raise ValueError(
                "CHAT_LLM_MODEL is required when CHAT_LLM_PROVIDER is not 'mock' and no enabled model "
                "profile is configured. Set an environment base model or create and enable a default profile."
            )
        if not any(profile.is_default for profile in profiles):
            raise ValueError("An enabled default model profile is required when CHAT_LLM_MODEL is empty.")
        for profile in profiles:
            _litellm_model_id(provider, profile.primary.model_id)
            _litellm_model_id(provider, profile.economy.model_id)
            for override in profile.stage_overrides.values():
                if override.model_id:
                    _litellm_model_id(provider, override.model_id)
    for configured_model in (
        settings.CHAT_LLM_ROUTER_MODEL,
        settings.CHAT_LLM_PLANNER_MODEL,
        settings.CHAT_LLM_WORKER_MODEL,
        settings.CHAT_LLM_WORKER_SUMMARY_MODEL,
        settings.CHAT_LLM_VERIFIER_MODEL,
        settings.CHAT_LLM_SYNTHESIZER_MODEL,
        settings.CHAT_LLM_ECONOMY_MODEL,
        settings.SANDBOX_LLM_MODEL,
    ):
        if configured_model.strip():
            _litellm_model_id(provider, configured_model)


async def initialize_chat_checkpoints() -> None:
    await _initialize_postgres_chat_checkpoints()


async def close_chat_checkpoints() -> None:
    global _chat_checkpoint_pool, _chat_graph
    pool = _chat_checkpoint_pool
    _chat_checkpoint_pool = None
    _chat_graph = None
    if pool is not None:
        await pool.close()


async def _initialize_postgres_chat_checkpoints() -> None:
    global _chat_checkpoint_pool, _chat_graph
    if _chat_checkpoint_pool is not None:
        return

    url = _postgres_checkpoint_url()
    min_size = settings.CHAT_CHECKPOINT_DATABASE_POOL_MIN_SIZE
    max_size = settings.CHAT_CHECKPOINT_DATABASE_POOL_MAX_SIZE
    if min_size < 0 or max_size < 1 or min_size > max_size:
        raise ValueError(
            "CHAT_CHECKPOINT_DATABASE_POOL_MIN_SIZE and CHAT_CHECKPOINT_DATABASE_POOL_MAX_SIZE "
            "must satisfy 0 <= min_size <= max_size and max_size >= 1"
        )

    pool: _DictRowPool = cast(
        _DictRowPool,
        AsyncConnectionPool(
            conninfo=url,
            min_size=min_size,
            max_size=max_size,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
        ),
    )
    try:
        await pool.open()
        await pool.wait()
        if settings.CHAT_CHECKPOINT_CREATE_TABLE:
            await _setup_postgres_checkpointer(pool)
        checkpointer = AsyncPostgresSaver(pool)
    except Exception:
        await pool.close()
        raise

    _chat_checkpoint_pool = pool
    _chat_graph = build_chat_graph(checkpointer)


async def _setup_postgres_checkpointer(pool: _DictRowPool) -> None:
    # Gunicorn workers run lifespan concurrently. LangGraph records each
    # migration version with a primary-key insert, so serialize setup across
    # workers to avoid a first-deploy migration race. Poll with the non-blocking
    # lock function: a blocking advisory-lock query can hold a virtual
    # transaction that conflicts with another worker's migration DDL.
    async with pool.connection() as connection:
        while True:
            cursor = await connection.execute(
                "SELECT pg_try_advisory_lock(hashtextextended('seizu-chat-checkpoint-setup', 0)) AS acquired"
            )
            row = await cursor.fetchone()
            if row is not None and row["acquired"]:
                break
            await asyncio.sleep(0.1)
        try:
            await AsyncPostgresSaver(connection).setup()
        finally:
            await connection.execute("SELECT pg_advisory_unlock(hashtextextended('seizu-chat-checkpoint-setup', 0))")


def _postgres_checkpoint_url() -> str:
    if not settings.CHAT_CHECKPOINT_DATABASE_URL.strip():
        raise ValueError("CHAT_CHECKPOINT_DATABASE_URL is required and must be a PostgreSQL URL")
    url = build_database_url(
        settings.CHAT_CHECKPOINT_DATABASE_URL.strip(),
        user=settings.CHAT_CHECKPOINT_DATABASE_USER,
        password=settings.CHAT_CHECKPOINT_DATABASE_PASSWORD,
    )
    if url.get_backend_name() != "postgresql":
        raise ValueError("CHAT_CHECKPOINT_DATABASE_URL must be a PostgreSQL URL")
    url = url.set(drivername="postgresql")
    return url.render_as_string(hide_password=False)
