"""The conversation's sandbox, as tools any chat agent calls directly.

One sandbox belongs to each conversation (:mod:`~reporting.services.sandbox_session`),
so files an earlier agent, or an earlier *turn*, left behind are still there.
The main agent, plan steps and sub-agents all use it through these tools; none
of them owns a sandbox of its own.

Every tool here is ``chat_only=True``: it never appears in the MCP server's
listing. Isolation is the safety mechanism -- no confirmation gate is needed
because the sandbox has no access to Seizu's internal services or credentials
(SBX-009).

This module also decides when a tool result is too large for an agent's context
and goes to a file in that sandbox instead (:func:`fit_tool_result`), and
materializes Agent Plugin skills that ship scripts.

The :class:`SandboxBackend` protocol and :func:`open_backend` are also consumed
by :mod:`reporting.services.sandbox_remediation`, which drives a sandbox itself
rather than through these tools. To add a provider, implement the protocol and
open it inside :func:`open_backend`; nothing here changes.
"""

import asyncio
import base64
import json
import logging
import posixpath
import uuid
from collections.abc import Callable, Collection
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from reporting import settings
from reporting.authnz import CurrentUser
from reporting.authnz.permissions import Permission
from reporting.services import chat_context, episodic_memory, report_store, sandbox_session
from reporting.services.mcp_builtins.base import BuiltinGroup, BuiltinTool
from reporting.services.payload_bounds import json_size_bytes
from reporting.services.result_limits import TEXT_TRUNCATION_MARKER
from reporting.services.sandbox_backend import SandboxBackend, workspace_note

logger = logging.getLogger(__name__)

GROUP = "sandbox"

# Where oversized results land in the sandbox. A fixed directory and a running
# number keep paths predictable in a transcript.
#
# Under /home/user, not /tmp: /tmp does not survive a pause/resume (measured --
# a file written to /tmp is gone after resume while the same file under
# /home/user is intact). Every receipt the session ledger carries between turns
# pointed into /tmp, so the cross-turn half of SBX-002/SBX-008 could never have
# worked: the next turn was always sent to read a file that no longer existed.
_RESULT_DIR = "/home/user/seizu_results"


def sandbox_result_dir() -> str:
    """Where agents' oversized results are written (SBX-010).

    Exposed so a caller putting a file where agents already look does not
    have to restate the path.
    """
    return _RESULT_DIR


# Below this a result is shown whatever else has been: a receipt would be no smaller.
_MIN_FILE_RESULT_CHARS = 2_000


@dataclass
class _AgentScope:
    """What one agent keeps to itself in a sandbox it shares."""

    # Names its Python variables; empty uses the interpreter's own.
    key: str = ""
    # What it is working on, recorded beside the files it saves.
    purpose: str = ""
    # Tokens of tool results it has been shown so far.
    inline_tokens: int = 0
    # Whether the interpreter holds variables under ``key``.
    ran_python: bool = False


_agent_scope: ContextVar[_AgentScope | None] = ContextVar("_sandbox_agent_scope", default=None)


def begin_agent_scope(key: str = "", *, purpose: str = "") -> None:
    """Start an agent's own Python variables and result allowance.

    The sandbox has one interpreter, so agents running side by side must each
    pass a distinct ``key`` or they overwrite each other's variables (SBX-024).
    """
    _agent_scope.set(_AgentScope(key=key, purpose=purpose))


def _scope() -> _AgentScope:
    return _agent_scope.get() or _AgentScope()


# In a function, as the main agent's variables are the interpreter's own globals.
_RELEASE_PYTHON = """\
def _seizu_release(key):
    import builtins, gc
    builtins.__dict__.get("_seizu_agents", {{}}).pop(key, None)
    gc.collect()
_seizu_release({key!r})
"""
_RELEASE_TIMEOUT_SECONDS = 10


async def release_agent_scope() -> None:
    """Free the calling agent's Python variables once it has finished (SBX-024).

    Best effort: the interpreter outlives the agent, and nothing reads them again.
    """
    scope = _scope()
    if not scope.key or not scope.ran_python:
        return
    scope.ran_python = False
    try:
        backend, _ = await _direct_backend()
        if backend is not None:
            await asyncio.wait_for(
                backend.run_python(_RELEASE_PYTHON.format(key=scope.key)), timeout=_RELEASE_TIMEOUT_SECONDS
            )
    except Exception:
        logger.warning("sandbox: could not free a finished agent's variables", exc_info=True)


# Rows returned per sample in a receipt: enough to show the shape, not the data.
_RECEIPT_SAMPLE_ROWS = 2


_ROW_CONTAINER_KEYS = ("results", "rows", "records", "items", "data")


def _result_rows(text: str) -> list[Any] | None:
    """Best-effort row list from a tool result, for describing it in a receipt.

    Tool results are strings by contract, so this parses rather than assumes.
    Returning ``None`` simply means the receipt describes bytes instead of rows.
    """
    located = _locate_rows(text)
    return None if located is None else located[1]


def _locate_rows(text: str) -> tuple[str | None, list[Any]] | None:
    """The rows and the key they live under, or None.

    The key matters to whoever reads the file: an agent that is not told it
    writes ``json.load(open(path))["results"] or ["rows"] or []`` and guesses,
    which is a wrong guess away from processing nothing at all.
    """
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None
    if isinstance(parsed, list):
        return (None, parsed)
    if isinstance(parsed, dict):
        for key in _ROW_CONTAINER_KEYS:
            value = parsed.get(key)
            if isinstance(value, list):
                return (key, value)
    return None


def _estimate_tokens(text: str) -> int:
    """Tokens ``text`` will cost the agent, for budgeting only.

    Tokens rather than bytes because what is being protected is a context
    window: the bytes-per-token ratio swings about twofold between prose and
    punctuation-dense JSON, and a lockfile is the second kind. ``count_tokens``
    is a local tokenizer with a content-hash cache, and falls back to a
    chars-per-token estimate when it cannot identify the model -- which is
    accurate enough for a threshold, and is why no model is threaded down here
    to get an exact count.
    """
    return chat_context.count_tokens(None, text)


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
    except (ValueError, TypeError):
        return False
    return True


def _inline_byte_limit() -> int:
    """The most bytes of a result, or of the receipt standing in for it, an agent is shown."""
    chat_limit = settings.CHAT_TOOL_RESULT_MAX_BYTES
    # 0 turns the chat limit off, as it does where results are fetched.
    return min(settings.SANDBOX_MAX_OUTPUT_BYTES, chat_limit) if chat_limit > 0 else settings.SANDBOX_MAX_OUTPUT_BYTES


def _fit_receipt(receipt: dict[str, Any], limit: int) -> str:
    """``receipt`` as JSON of at most ``limit`` bytes, dropping description to fit.

    Columns and keys are dropped from the end, and counted; then whatever else
    describes the data; then everything but where the file is. That last form is
    returned whatever its size, as without it the result is lost.
    """

    def _render() -> str:
        return json.dumps(receipt, default=str)

    rendered = _render()
    for field in ("columns", "keys"):
        entries = receipt.get(field)
        if len(rendered) <= limit:
            return rendered
        if not isinstance(entries, dict):
            continue
        receipt[field] = {}
        receipt[f"{field}_not_shown"] = len(entries)
        room = limit - len(_render())
        for shown, (name, described) in enumerate(entries.items(), start=1):
            # The braces stand for the separator before the next entry.
            room -= len(json.dumps({name: described}))
            if room < 0:
                break
            receipt[field][name] = described
            receipt[f"{field}_not_shown"] = len(entries) - shown
        rendered = _render()
    for field in ("sample", "head", *_TRUNCATION_FIELDS[1:]):
        if len(rendered) <= limit:
            return rendered
        receipt.pop(field, None)
        rendered = _render()
    if len(rendered) <= limit:
        return rendered
    kept = ("status", "saved_to", "bytes", "truncated")
    return json.dumps({field: receipt[field] for field in kept if field in receipt})


def _file_result_receipt(path: str, text: str) -> str:
    """Describe a result too large to return, which was written to the sandbox.

    Carries shape so the agent can write code against the file without having
    read it (SBX-012): columns for rows, an outline for any other JSON object,
    and otherwise the first ``SANDBOX_PREVIEW_MAX_BYTES``. The wording states the
    situation rather than recommending a habit: this result *cannot* be returned,
    so reading the file is the only way to see it. Never larger than what an
    agent may be shown (:func:`_fit_receipt`).
    """
    receipt: dict[str, Any] = {
        "status": "too_large_to_return",
        "saved_to": path,
        "bytes": len(text.encode()),
    }
    located = _locate_rows(text)
    rows = None if located is None else located[1]
    if located is not None and rows is not None:
        container, _ = located
        receipt["rows"] = len(rows)
        receipt["rows_at"] = container
        columns = _column_profile(rows)
        if columns:
            receipt["columns"] = columns
        else:
            # Rows that are not objects have no columns to profile. A large one is
            # shown by example: a row can be most of the file.
            share = max(0, settings.SANDBOX_PREVIEW_MAX_BYTES) // _RECEIPT_SAMPLE_ROWS
            receipt["sample"] = [
                row if len(json.dumps(row, default=str)) <= share else _example_of(row)
                for row in rows[:_RECEIPT_SAMPLE_ROWS]
            ]
    elif outline := _object_outline(text, max(0, settings.SANDBOX_PREVIEW_MAX_BYTES)):
        receipt["keys"] = outline
    else:
        head_budget = max(0, settings.SANDBOX_PREVIEW_MAX_BYTES)
        if head_budget:
            receipt["lines"] = text.count("\n") + 1
            receipt["head"] = _truncate_bytes(text, head_budget)
    marker = _truncation_marker(text)
    receipt.update(marker)
    is_json = rows is not None or _is_json(text)
    access = "json.load(open(path))" if is_json else "open(path).read()"
    contents = "rows" if rows is not None else "data" if is_json else "text"
    if receipt.get("rows_at"):
        access += f'["{receipt["rows_at"]}"]'
    receipt["next_step"] = (
        (
            f"{path} holds only part of the result, which was cut at a limit: do not treat it as complete, and "
            "narrow or aggregate the call if you need the rest. For the file, "
            if marker
            else f"The full result is in {path}; "
        )
        + f"only its shape above was returned. Process the file with "
        f"sandbox__run_python ({access} gives the {contents}). "
        "Re-running this call will return this same receipt."
    )
    return _fit_receipt(receipt, _inline_byte_limit())


#: What a result that was cut on the way here says about it (``Truncation.fields``).
_TRUNCATION_FIELDS = ("truncated", "truncated_reasons", "total_rows", "total_rows_at_least")


def _truncation_marker(text: str) -> dict[str, Any]:
    """The fields saying a saved result is incomplete; empty when it is whole."""
    if text.endswith(TEXT_TRUNCATION_MARKER):
        return {"truncated": True, "truncated_reasons": ["byte_limit"]}
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict) or parsed.get("truncated") is not True:
        return {}
    return {field: parsed[field] for field in _TRUNCATION_FIELDS if field in parsed}


#: A string value this short is shown whole in an outline: it is a note or a
#: setting, not the data that made the result large.
_OUTLINE_STRING_CHARS = 600
_OUTLINE_MAX_KEYS = 40


def _object_outline(text: str, budget: int) -> dict[str, str] | None:
    """What each key of a JSON object holds, or None for anything else.

    Described in words, like a column profile, so that the description cannot be
    taken for the file's own structure. Short values are given whole while they
    fit in ``budget`` bytes together, and by example after that. A list gives its
    length and first items, a second ``budget`` shared between the lists.
    """
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict) or not parsed or not budget:
        return None
    share = budget // max(1, sum(isinstance(value, list) for value in parsed.values()))
    strings_left = budget
    outline: dict[str, str] = {}
    for position, (name, value) in enumerate(list(parsed.items())[:_OUTLINE_MAX_KEYS], start=1):
        key = _example_of(name)
        if key != name:
            # Said to be cut, and numbered: keys can share a beginning.
            key = f"{key} (key {position}, cut from {len(name)} characters)"
        if isinstance(value, list):
            first: list[Any] = []
            left = share
            for item in value:
                left -= len(json.dumps(item, default=str))
                if left < 0:
                    break
                first.append(item)
            shown = f", starting {json.dumps(first, default=str)}" if first else ""
            outline[key] = f"list of {len(value)}{shown}"
        elif isinstance(value, dict):
            outline[key] = f"object with {len(value)} keys"
        elif (
            isinstance(value, str)
            and len(value) <= _OUTLINE_STRING_CHARS
            and (size := len(json.dumps(value))) <= strings_left
        ):
            strings_left -= size
            outline[key] = f"str = {json.dumps(value)}"
        else:
            outline[key] = f"{type(value).__name__} = {json.dumps(_example_of(value), default=str)}"
    return outline


_PROFILE_SAMPLE_ROWS = 20


_PROFILE_EXAMPLE_CHARS = 60


def _example_of(value: Any) -> Any:
    """A bounded exemplar: enough to show the format, never the payload."""
    if isinstance(value, str):
        return value if len(value) <= _PROFILE_EXAMPLE_CHARS else value[:_PROFILE_EXAMPLE_CHARS] + "..."
    if isinstance(value, dict):
        return f"{{{len(value)} keys}}"
    if isinstance(value, list):
        return f"[{len(value)} items]"
    return value


def _column_profile(rows: list[Any]) -> dict[str, str]:
    """Per column, its type(s) and one short example, across the first rows.

    Replaces handing back whole sample rows. An agent reads a receipt to
    write code against the file, and for that it needs names, types and the
    *shape* of a value -- that a severity is ``"high"`` and not ``"HIGH"``, that
    a timestamp is ``"2026-05-13T16:16:57.303000000"`` and not an epoch. Two
    whole rows carry that too, but at a cost that scales with row width and
    covers only whatever those two rows happened to contain: on a 15-column
    vulnerability row, most of the budget went to advisory prose and URLs.
    A bounded example per column is smaller, and describes every column.

    Types are unioned across the sample, so a column that is sometimes null
    says so rather than depending on which row was looked at.
    """
    profile: dict[str, dict[str, Any]] = {}  # name -> {"types": [...], "example": Any}
    for row in rows[:_PROFILE_SAMPLE_ROWS]:
        if not isinstance(row, dict):
            continue
        for key, value in row.items():
            entry = profile.setdefault(key, {"types": [], "example": None})
            type_name = "null" if value is None else type(value).__name__
            if type_name not in entry["types"]:
                entry["types"].append(type_name)
            if entry["example"] is None and value is not None:
                entry["example"] = _example_of(value)
    # "type = example" as one string rather than a nested object: the consumer
    # is a model reading JSON, and the object form spent about fifteen
    # characters of scaffolding per column -- on a fifteen-column row that ate
    # the whole saving over sending sample rows.
    described: dict[str, str] = {}
    for key, entry in profile.items():
        types = "|".join(entry["types"])
        described[key] = types if entry["example"] is None else f"{types} = {json.dumps(entry['example'], default=str)}"
    return described


def _result_columns(rows: list[Any] | None) -> list[str]:
    columns: list[str] = []
    for row in rows or []:
        if isinstance(row, dict):
            for key in row:
                if key not in columns:
                    columns.append(key)
    return columns


def _record_receipt(
    path: str,
    tool_name: str,
    purpose: str,
    backend: SandboxBackend,
    rows: list[Any] | None,
) -> None:
    """Tell the conversation's ledger that this data is now on disk.

    The receipt covers the rest of *this* agent's work; the ledger entry is what
    survives the turn. See SBX-008 in docs/root/dev/decisions/sandbox.md.
    """
    ledger = episodic_memory.current_session_ledger()
    if ledger is None:
        return
    ledger.record_receipt(
        path=path,
        source=tool_name,
        purpose=purpose,
        sandbox_id=getattr(backend, "sandbox_id", "") or "",
        rows=len(rows) if rows is not None else None,
        columns=_result_columns(rows),
    )


def sandbox_available(permissions: Collection[str] | None = None) -> bool:
    """Whether chat has the sandbox tools, for someone holding ``permissions`` if given.

    Anything that puts files in the sandbox for an agent, or tells one about it,
    asks this first: the sandbox can be on with its tools left out of
    ``MCP_ENABLED_BUILTINS``, and nothing could then read them.
    """
    from reporting.services.mcp_builtins import find_builtin

    if find_builtin(f"{GROUP}__run_python", include_chat_only=True) is None:
        return False
    return permissions is None or Permission.SANDBOX_DELEGATE.value in permissions


def _can_save_results(current_user: CurrentUser | None) -> bool:
    return (
        current_user is not None
        and sandbox_available(current_user.permissions)
        and sandbox_session.current_sandbox_session() is not None
    )


def result_fetch_limits(current_user: CurrentUser | None) -> tuple[int, int]:
    """The (rows, bytes) to fetch a tool result with, before it is fitted.

    Far above the in-context limits when an oversized result can be saved to a
    file, because it cannot be known to be oversized until it is fetched.
    """
    rows, size = settings.CHAT_TOOL_RESULT_MAX_ROWS, settings.CHAT_TOOL_RESULT_MAX_BYTES
    if not _can_save_results(current_user):
        return rows, size
    return max(rows, settings.SANDBOX_FILE_RESULT_MAX_ROWS), max(size, settings.SANDBOX_FILE_RESULT_MAX_BYTES)


async def fit_tool_result(current_user: CurrentUser | None, tool_name: str, text: str) -> str:
    """``text``, or a receipt for the sandbox file it was saved to.

    Decided by size and never by the model (SBX-002), on any of three limits:
    rows, bytes, and what this agent has already been shown (SBX-013).
    """
    if not _can_save_results(current_user):
        return text
    scope = _scope()
    rows = _result_rows(text)
    tokens = _estimate_tokens(text)
    allowance = max(0, settings.SANDBOX_INLINE_RESULT_BUDGET_TOKENS)
    limit = _inline_byte_limit()
    fits = (rows is None or len(rows) <= settings.CHAT_TOOL_RESULT_MAX_ROWS) and not (
        allowance and scope.inline_tokens + tokens > allowance
    )
    # A result smaller than its own receipt is not worth a file, unless it is over
    # the byte limit, which always holds.
    if len(text.encode()) <= limit and (fits or len(text) <= _MIN_FILE_RESULT_CHARS):
        scope.inline_tokens += tokens
        return text
    backend, reason = await _direct_backend()
    path = _result_path(tool_name, "json" if _is_json(text) else "txt")
    try:
        if backend is None:
            raise RuntimeError(reason)
        await backend.write_file(path, text)
    except Exception:
        logger.warning("sandbox: could not save an oversized %s result", tool_name, exc_info=True)
        return _cut_result(text, limit)
    _record_receipt(path, tool_name, scope.purpose, backend, rows)
    return _file_result_receipt(path, text)


def _cut_result(text: str, max_bytes: int) -> str:
    """``text`` within the row and byte limits, for a result that could not be saved."""
    from reporting.services import mcp_runtime

    located = _locate_rows(text)
    if located is not None:
        text = mcp_runtime.bounded_text(
            json.loads(text),
            max_rows=settings.CHAT_TOOL_RESULT_MAX_ROWS,
            max_bytes=max_bytes,
            collection_key=located[0],
        )
    return _truncate_bytes(text, max_bytes)


def _result_path(name: str, suffix: str) -> str:
    # Unique per call: agents sharing the sandbox run side by side.
    return f"{_RESULT_DIR}/{name}_{uuid.uuid4().hex[:8]}.{suffix}"


def _truncate_bytes(text: str, max_bytes: int) -> str:
    """Cap text to ``max_bytes`` UTF-8 bytes, a ``[truncated]`` marker included.

    Applied to every inner tool result before it is fed back to the sandbox agent
    (not just the final answer), so a large file read or noisy command can't blow
    up the inner model's context, memory, latency, or provider spend.
    """
    encoded = text.encode()
    if len(encoded) <= max_bytes:
        return text
    marker = "\n[truncated]"
    if max_bytes <= len(marker):
        return encoded[:max_bytes].decode(errors="ignore")
    return encoded[: max_bytes - len(marker)].decode(errors="ignore") + marker


def _sandbox_enabled() -> bool:
    from reporting import settings

    return settings.SANDBOX_ENABLED


async def _direct_backend() -> tuple[Any, str]:
    """The conversation's sandbox, for a tool the *outer* agent called.

    Returns ``(backend, "")`` or ``(None, reason)``. There is no private
    fallback: a sandbox nobody holds the id of would take the file with it when
    the call ended, which is the opposite of what these tools are for.
    """
    session = sandbox_session.current_sandbox_session()
    if session is None:
        return None, "The sandbox is only available inside a chat conversation."
    try:
        return await session.backend(), ""
    except Exception as exc:
        # A step that attaches rather than owns cannot open one (SBX-015); so
        # can a provider outage. Either way the caller gets a reason, not a
        # traceback.
        logger.warning("sandbox: could not open the conversation sandbox for a direct call", exc_info=True)
        return None, f"Could not open the conversation's sandbox: {_safe_error(exc)}"


async def _handle_write_file(args: dict[str, Any], current_user: CurrentUser | None) -> Any:
    backend, reason = await _direct_backend()
    if backend is None:
        return {"error": reason}
    path, content = str(args.get("path") or ""), str(args.get("content") or "")
    if not path:
        return {"error": "path is required"}
    try:
        message = await backend.write_file(path, content)
    except Exception as exc:
        return {"error": f"Could not write {path}: {_safe_error(exc)}"}
    # A receipt, so every later agent is told the file is there without the
    # caller having to name it in each task. This is what makes priming a file
    # useful to agents that have not been written yet (SBX-008, SBX-016).
    _record_receipt(path, "sandbox__write_file", str(args.get("purpose") or f"written to {path}"), backend, None)
    return {"result": message, "path": path}


async def _handle_read_file(args: dict[str, Any], current_user: CurrentUser | None) -> Any:
    backend, reason = await _direct_backend()
    if backend is None:
        return {"error": reason}
    path = str(args.get("path") or "")
    if not path:
        return {"error": "path is required"}
    try:
        content = await backend.read_file(path)
    except Exception as exc:
        return {"error": f"Could not read {path}: {_safe_error(exc)}"}
    if _fits_response(content):
        return {"result": content}
    # Said outright: a cut file is otherwise easily taken for the whole of it.
    return _cut_response(
        content,
        _truncate_bytes,
        truncated=True,
        note=f"This is the beginning of a {len(content.encode())}-byte file. "
        "Process the whole of it with sandbox__run_python.",
    )


async def _handle_list_files(args: dict[str, Any], current_user: CurrentUser | None) -> Any:
    backend, reason = await _direct_backend()
    if backend is None:
        return {"error": reason}
    try:
        listing = await backend.list_files(str(args.get("path") or _RESULT_DIR))
        return {"result": listing} if _fits_response(listing) else _cut_response(listing, _truncate_bytes)
    except Exception as exc:
        return {"error": f"Could not list files: {_safe_error(exc)}"}


def _response_bytes_left(response: dict[str, Any]) -> int:
    """How far ``response`` is under the chat limit, which refuses a larger one whole."""
    limit = settings.CHAT_TOOL_RESULT_MAX_BYTES
    return limit - json_size_bytes(response, indent=2) if limit > 0 else 0


def _fits_response(text: str, **fields: Any) -> bool:
    return (
        len(text.encode()) <= settings.SANDBOX_MAX_OUTPUT_BYTES
        and _response_bytes_left({"result": text, **fields}) >= 0
    )


def _cut_response(text: str, cut: Callable[[str, int], str], **fields: Any) -> dict[str, Any]:
    """``text`` cut until it, with ``fields``, is a response chat accepts."""
    size = settings.SANDBOX_MAX_OUTPUT_BYTES
    while True:
        response = {"result": cut(text, size), **fields}
        if size <= 0 or _response_bytes_left(response) >= 0:
            return response
        size = size * 9 // 10


def _both_ends(text: str, limit: int) -> str:
    encoded = text.encode()
    half = limit // 2
    return (
        encoded[:half].decode(errors="ignore")
        + f"\n[... {len(encoded) - 2 * half} bytes not shown ...]\n"
        + encoded[len(encoded) - half :].decode(errors="ignore")
    )


async def _command_output(name: str, text: str, backend: SandboxBackend, **fields: Any) -> dict[str, Any]:
    """What a command printed, or its two ends and the file holding the rest."""
    if _fits_response(text, **fields):
        return {"result": text, **fields}
    path = _result_path(name, "txt")
    try:
        await backend.write_file(path, text)
    except Exception:
        logger.warning("sandbox: could not save the full output of %s", name, exc_info=True)
        return _cut_response(text, _both_ends, truncated=True, **fields)
    _record_receipt(path, f"sandbox__{name}", _scope().purpose, backend, None)
    return _cut_response(
        text,
        _both_ends,
        truncated=True,
        saved_to=path,
        note="The complete output is in saved_to.",
        **fields,
    )


_ISOLATED_PYTHON = """\
def _seizu_run(source, key):
    import ast, builtins
    try:
        source = get_ipython().input_transformer_manager.transform_cell(source)
    except NameError:
        pass
    agents = builtins.__dict__.setdefault("_seizu_agents", {{}})
    scope = agents.setdefault(key, {{"__name__": "__main__"}})
    tree = ast.parse(source)
    last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) else None
    exec(compile(tree, "<cell>", "exec"), scope)
    if last is not None:
        value = eval(compile(ast.Expression(last.value), "<cell>", "eval"), scope)
        if value is not None:
            print(repr(value))
_seizu_run({code!r}, {key!r})
"""


def _python_for_agent(code: str) -> str:
    """``code``, run among the calling agent's own variables.

    They persist between that agent's calls, as they would in a notebook.
    """
    key = _scope().key
    return _ISOLATED_PYTHON.format(code=code, key=key) if key else code


async def _handle_run_python(args: dict[str, Any], current_user: CurrentUser | None) -> Any:
    backend, reason = await _direct_backend()
    if backend is None:
        return {"error": reason}
    code = str(args.get("code") or "")
    if not code.strip():
        return {"error": "code is required"}
    _scope().ran_python = True
    try:
        output = await backend.run_python(_python_for_agent(code))
    except Exception as exc:
        return {"error": f"Could not run the code: {_safe_error(exc)}"}
    return await _command_output("run_python", output, backend)


async def _handle_run_bash(args: dict[str, Any], current_user: CurrentUser | None) -> Any:
    backend, reason = await _direct_backend()
    if backend is None:
        return {"error": reason}
    command = str(args.get("command") or "")
    if not command.strip():
        return {"error": "command is required"}
    try:
        output = await backend.run_bash(command)
    except Exception as exc:
        return {"error": f"Could not run the command: {_safe_error(exc)}"}
    return await _command_output("run_bash", output, backend)


def _plugin_skill_root(skill: Any) -> str:
    digest = skill.package_digest[:12]
    return f"/home/user/seizu_plugins/{skill.plugin_id}/{skill.revision}-{digest}/skills/{skill.portable_name}"


async def materialize_plugin_skill(skill: Any) -> str | None:
    """Materialize one immutable plugin skill in the conversation sandbox.

    Opens the conversation's sandbox if it is not open yet: the callers that
    reach here have already established that this skill ships code and that the
    caller may run it (SBX-018).
    """
    session = sandbox_session.current_sandbox_session()
    if session is None:
        return None
    backend = await session.backend()
    root = _plugin_skill_root(skill)
    marker = f"{root}/.seizu-package-digest"
    try:
        if (await backend.read_file(marker)).strip() == skill.package_digest:
            return root
    except Exception:
        pass
    files = await report_store.list_plugin_files(skill.plugin_id, skill.revision)
    prefix = f"{skill.source_path}/"
    entries: list[tuple[str, str, int]] = []
    for info in files:
        if not info.path.startswith(prefix):
            continue
        relative = info.path.removeprefix(prefix)
        if not relative or posixpath.normpath(relative).startswith("../"):
            continue
        file = await report_store.read_plugin_file(skill.plugin_id, info.path, skill.revision)
        if file is None:
            continue
        mode = 0o755 if file.executable or relative.startswith("scripts/") else 0o644
        entries.append((f"{root}/{relative}", base64.b64encode(file.content).decode(), mode))
    if entries:
        # One round trip for the whole tree. Per-file `run_python` calls inlined
        # each file's base64 into its own program, so a package with large
        # assets built a program many times the size of the asset, N times over.
        payload = json.dumps(entries)
        code = (
            "import base64, json, os\n"
            f"for path, blob, mode in json.loads({payload!r}):\n"
            "    os.makedirs(os.path.dirname(path), exist_ok=True)\n"
            "    open(path, 'wb').write(base64.b64decode(blob))\n"
            "    try:\n"
            "        os.chmod(path, mode)\n"
            "    except OSError:\n"
            "        pass\n"
            "print('SEIZU_PLUGIN_FILES_WRITTEN')\n"
        )
        if "SEIZU_PLUGIN_FILES_WRITTEN" not in await backend.run_python(code):
            return None
    await backend.write_file(marker, skill.package_digest)
    try:
        return root if (await backend.read_file(marker)).strip() == skill.package_digest else None
    except Exception:
        return None


async def _handle_run_script(args: dict[str, Any], current_user: CurrentUser | None) -> Any:
    plugin_id = str(args.get("plugin_id") or "")
    skill_id = str(args.get("skill_id") or "")
    script = str(args.get("script") or "")
    arguments = args.get("arguments") or []
    if not isinstance(arguments, list) or not all(isinstance(item, str) for item in arguments):
        return {"error": "arguments must be an array of strings"}
    normalized = posixpath.normpath(script)
    if not script or script.startswith("/") or normalized.startswith("../") or normalized == "..":
        return {"error": "script must be relative to the skill's scripts directory"}
    skill = await report_store.get_enabled_plugin_skill(plugin_id, skill_id)
    if skill is None or not skill.has_scripts:
        return {"error": "Plugin skill or scripts not found"}
    package_path = f"{skill.source_path}/scripts/{normalized}"
    if await report_store.read_plugin_file(plugin_id, package_path, skill.revision) is None:
        return {"error": "Script not found in the published plugin revision"}
    backend, reason = await _direct_backend()
    if backend is None:
        return {"error": reason}
    root = await materialize_plugin_skill(skill)
    if root is None:
        return {"error": "Could not materialize the plugin skill"}
    path = f"{root}/scripts/{normalized}"
    argv_json = json.dumps([path, *arguments])
    env_json = json.dumps({"HOME": "/home/user", "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"})
    code = (
        "import json, os, subprocess\n"
        f"argv=json.loads({argv_json!r})\n"
        f"env=json.loads({env_json!r})\n"
        # A workspace that does not keep the executable bit (an object-store
        # mount) still runs the script, through the interpreter it names.
        "if not os.access(argv[0], os.X_OK):\n"
        "    first=open(argv[0], 'rb').readline().decode(errors='replace').strip()\n"
        "    if first.startswith('#!') and first[2:].split():\n"
        "        argv=first[2:].split()+argv\n"
        f"result=subprocess.run(argv, cwd={root!r}, env=env, capture_output=True, text=True,"
        f" timeout={settings.SANDBOX_SCRIPT_TIMEOUT_SECONDS})\n"
        "print(json.dumps({'returncode': result.returncode, 'stdout': result.stdout, 'stderr': result.stderr}))\n"
    )
    try:
        output = await backend.run_python(code)
        try:
            result = json.loads(output)
        except json.JSONDecodeError:
            return {
                "error": "The script did not finish",
                **await _command_output("run_script", output, backend, script=script),
            }
        response = {**result, "script": script}
        printed = str(result.get("stdout") or "") + str(result.get("stderr") or "")
        if len(printed.encode()) <= settings.SANDBOX_MAX_OUTPUT_BYTES and _response_bytes_left(response) >= 0:
            return response
        return await _command_output("run_script", printed, backend, returncode=result.get("returncode"), script=script)
    except Exception as exc:
        return {"error": f"Could not run plugin script: {_safe_error(exc)}"}


def _safe_error(exc: Exception) -> str:
    return f"{exc.__class__.__name__}: {exc}"[:400]


def _workspace_suffix() -> str:
    note = workspace_note()
    return f" {note}" if note else ""


def _direct_tools() -> list[BuiltinTool]:
    """The sandbox tools, offered from the first call whatever has been disclosed.

    Code in the sandbox reaches nothing of Seizu's, so none of them asks for
    confirmation (SBX-009, SBX-016).
    """
    shared: dict[str, Any] = {
        "group": GROUP,
        "required_permissions": [Permission.SANDBOX_DELEGATE.value],
        "enabled": _sandbox_enabled,
        "chat_only": True,
        "chat_safe_without_confirmation": True,
        "always_disclosed": True,
    }
    script_shared: dict[str, Any] = {**shared, "always_disclosed": False}
    return [
        BuiltinTool(
            name="sandbox__write_file",
            description=(
                "Write a file into the conversation's sandbox. Use this to put data where code can "
                "work on it -- query results to reshape, a document to process -- instead of passing "
                "it through a prompt. The file persists for the conversation, and later "
                "agents and turns are told it is there. Give `purpose` so that notice says what "
                "the file holds." + _workspace_suffix()
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path, under /home/user."},
                    "content": {"type": "string", "description": "File contents."},
                    "purpose": {"type": "string", "description": "What the file holds, for later readers."},
                },
                "required": ["path", "content"],
            },
            handler=_handle_write_file,
            **shared,
        ),
        BuiltinTool(
            name="sandbox__read_file",
            description=(
                "Read a file from the conversation's sandbox. Bounded output: for a large file, "
                "process it with sandbox__run_python rather than reading it whole."
            ),
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Absolute path to read."}},
                "required": ["path"],
            },
            handler=_handle_read_file,
            **shared,
        ),
        BuiltinTool(
            name="sandbox__list_files",
            description=(
                "List a directory in the conversation's sandbox. Defaults to the directory where "
                "saved tool results are kept, which is where earlier work leaves its data."
            ),
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Directory to list."}},
            },
            handler=_handle_list_files,
            **shared,
        ),
        BuiltinTool(
            name="sandbox__run_script",
            description=(
                "Run a script from an installed Agent Plugin skill in the isolated conversation sandbox. "
                "The published package selects the executable; arguments are passed as an argv array without a shell."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "plugin_id": {"type": "string"},
                    "skill_id": {"type": "string"},
                    "script": {"type": "string", "description": "Path relative to the skill's scripts directory."},
                    "arguments": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["plugin_id", "skill_id", "script"],
            },
            handler=_handle_run_script,
            **script_shared,
        ),
        BuiltinTool(
            name="sandbox__run_python",
            description=(
                "Run Python in the conversation's sandbox and return its output. Variables stay defined "
                "between your calls. Use it for every calculation, and to work through saved files "
                "instead of reading them." + _workspace_suffix()
            ),
            input_schema={
                "type": "object",
                "properties": {"code": {"type": "string", "description": "Python source to run."}},
                "required": ["code"],
            },
            handler=_handle_run_python,
            **shared,
        ),
        BuiltinTool(
            name="sandbox__run_bash",
            description=(
                "Run a shell command in the conversation's sandbox and return stdout, stderr and a non-zero "
                "exit code. Output too long to show is saved to a file." + _workspace_suffix()
            ),
            input_schema={
                "type": "object",
                "properties": {"command": {"type": "string", "description": "Shell command to run."}},
                "required": ["command"],
            },
            handler=_handle_run_bash,
            **shared,
        ),
    ]


GROUP_DEF = BuiltinGroup(name=GROUP, tools=_direct_tools())
