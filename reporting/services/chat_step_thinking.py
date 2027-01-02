"""Keep what the planner and its steps thought, so a reloaded turn still shows it (AGT-071).

This thinking reaches the browser as detail events and is part of nothing
either returns. :class:`StepThinkingRecorder` copies it on its way past and
writes it to the report store; :func:`add_to_history` puts it back among
the message's details when the conversation is read.

Rows are filed by run: the admitted turn, or an id of its own for a headless
run. The assistant message a run ends with names the run, which is how a
message finds its thinking.
"""

import logging
from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig

from reporting.schema.chat import ChatHistoryMessage, ChatStepThinking
from reporting.services import report_store

logger = logging.getLogger(__name__)

#: Response metadata naming the runs whose thinking belongs to a message. A
#: list, since a continued answer merges two runs' messages into one.
RUNS_METADATA_KEY = "seizu_thinking_runs"


def _run_id(config: RunnableConfig) -> str:
    run_id = (config.get("configurable") or {}).get("run_id")
    return run_id if isinstance(run_id, str) else ""


def message_metadata(config: RunnableConfig) -> dict[str, Any]:
    """Metadata that ties an assistant message to this run's thinking."""
    run_id = _run_id(config)
    return {RUNS_METADATA_KEY: [run_id]} if run_id else {}


class StepThinkingRecorder:
    """A detail writer that passes everything on and remembers the thinking."""

    def __init__(self, writer: Any) -> None:
        self._writer = writer
        self._entries: dict[str, ChatStepThinking] = {}

    def __call__(self, chunk: Any) -> None:
        if self._writer is not None:
            self._writer(chunk)
        data = chunk.get("data") if isinstance(chunk, dict) and chunk.get("kind") == "detail" else None
        if not isinstance(data, dict) or data.get("kind") != "thinking":
            return
        # Each frame carries the whole body so far, so the last one is the entry,
        # finished or not: a call that failed part-way still thought.
        detail_id = str(data.get("detail_id") or chunk.get("id"))
        self._entries[detail_id] = ChatStepThinking(
            step_id=str(data.get("step_id") or ""),
            detail_id=detail_id,
            title=str(data.get("title") or "Thinking"),
            body=str(data.get("body") or ""),
        )

    async def save(self, config: RunnableConfig) -> None:
        """Store what was recorded. Best effort: a failure never fails the step."""
        from reporting.services import chat_graph

        entries, self._entries = list(self._entries.values()), {}
        run_id = _run_id(config)
        current_user = chat_graph._current_user_from_config(config)
        thread_id = chat_graph._client_thread_id_from_config(config)
        if not entries or not run_id or current_user is None or not thread_id:
            return
        try:
            await report_store.save_chat_step_thinking(current_user.user.user_id, thread_id, run_id, entries)
        except Exception:
            logger.warning("Could not save a plan's thinking", extra={"run_id": run_id}, exc_info=True)


def _message_runs(message: Any) -> list[str]:
    runs = message.response_metadata.get(RUNS_METADATA_KEY) if isinstance(message, AIMessage) else None
    return [run for run in runs if isinstance(run, str)] if isinstance(runs, list) else []


async def add_to_history(user_id: str, thread_id: str, messages: list[Any], history: list[ChatHistoryMessage]) -> None:
    """Add stored thinking to the details of the messages it led to.

    ``messages`` are the persisted messages ``history`` was made from, and
    ``user_id`` the conversation's owner, who may not be the reader. Best effort:
    the conversation is still worth returning without it.
    """
    runs_by_message = {str(message.id): runs for message in messages if (runs := _message_runs(message))}
    run_ids = sorted({run for runs in runs_by_message.values() for run in runs})
    if not run_ids:
        return
    try:
        stored = await report_store.list_chat_step_thinking(user_id, thread_id, run_ids)
    except Exception:
        logger.warning("Could not read plans' thinking", exc_info=True)
        return
    for item in history:
        runs = runs_by_message.get(item.id, [])
        thinking: list[dict[str, object]] = [
            {
                "kind": "thinking",
                "title": entry.title,
                "status": "completed",
                "detail_id": entry.detail_id,
                "body": entry.body,
                **({"step_id": entry.step_id} if entry.step_id else {}),
            }
            for run in runs
            for entry in stored.get(run, [])
        ]
        if not thinking:
            continue
        metadata = item.metadata or {}
        details = metadata.get("details")
        # First, where planning happened: the reader files an entry that names no
        # step by whether a step had begun when it arrived.
        item.metadata = {**metadata, "details": [*thinking, *(details if isinstance(details, list) else [])]}
