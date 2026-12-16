"""Sandbox provider backed by Amazon Bedrock AgentCore Runtime.

Each conversation's sandbox is one AgentCore *runtime session*: its
``runtimeSessionId`` is the :attr:`SandboxBackend.sandbox_id`, every operation
is one ``InvokeAgentRuntime`` call carrying a ``seizu-sandbox/1`` request
(:mod:`reporting.services.sandbox_protocol`), and the container answering it is
an image built outside this repository to that protocol.

Lifecycle, mapped onto the contract :func:`sandbox_backend.open_backend` keeps
for every provider (SBX-006, SBX-007, SBX-015, SBX-021):

- **create** -- a new session id, warmed with ``hello`` writing the marker.
- **suspend** -- ``StopRuntimeSession``. The workspace persists (session storage
  or the S3 mount); processes and Python state do not.
- **resume** -- invoke the same id: AgentCore starts a fresh microVM and
  restores the workspace. A missing marker means the workspace is gone, which is
  the terminal case: a new session replaces it.
- **kill** -- stop the session, then delete the workspace (the S3 prefix, marker
  last, for ``s3``; for session storage a ``wipe`` in a freshly started session,
  then a second stop).

Data-plane calls are retried by :func:`_with_retries`, never by the SDK, so code
never runs twice; they run on thread pools of their own, code apart from
everything else (:func:`run_blocking`).

There are two runtimes, each described by a :class:`RuntimeSpec`: the chat
sandbox's (``SANDBOX_BEDROCK_*``, :func:`sandbox_runtime`) and the coding
agent's (``SANDBOX_AGENT_BEDROCK_*``, :func:`agent_runtime`), which remediation
runs on. They differ in what the sandbox may reach -- the agent's has internet
access and a role that can call Bedrock models, the chat sandbox's must have
neither -- so they are never the same runtime (SBX-022).

Each runtime is provisioned by :mod:`reporting.services.sandbox_bedrock_runtime`,
or by an operator; this module only finds it (and, for an operator's runtime,
has it checked).
"""

import asyncio
import base64
import codecs
import contextlib
import contextvars
import functools
import json
import logging
import random
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from botocore.exceptions import ConnectionClosedError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError

from reporting.services import get_boto_client
from reporting.services.sandbox_protocol import (
    EXEC_CAPABILITY,
    MARKER_FILENAME,
    PROTOCOL_VERSION,
    ErrorCode,
    ExecReadResult,
    ExecStartResult,
    HelloResult,
    ListFilesResult,
    Op,
    ReadFileResult,
    RunBashResult,
    RunPythonResult,
    SandboxMarker,
    SandboxRequest,
    SandboxResponse,
    WipeResult,
    WriteFileResult,
)

logger = logging.getLogger(__name__)

#: Prefix of every session id Seizu creates. Also how a resume id from another
#: provider is recognised: an E2B id handed to AgentCore is a validation error,
#: not a missing sandbox, and would otherwise wedge the thread.
SESSION_ID_PREFIX = "seizu-"
_SESSION_ID_RE = re.compile(r"^seizu-[0-9a-f]{32}$")

#: Longest a synchronous InvokeAgentRuntime may run, less a margin for the
#: response to come back before the service gives up on it.
_MAX_INVOKE_SECONDS = 840

#: Timeout for the operations that only move bytes.
_FILE_OP_TIMEOUT_SECONDS = 120

#: How long a brand-new session may answer 409 while it is provisioned.
_PROVISION_RETRY_SECONDS = 60.0

#: Pages a listing walks before giving up (mirrors the E2B listing's bound).
_MAX_LIST_PAGES = 200

#: Attempts at a data-plane call that fails in a way worth retrying (throttling,
#: a connection that never opened, or -- for an operation that can be repeated --
#: a server error or lost response). Provisioning conflicts are bounded by
#: _PROVISION_RETRY_SECONDS instead.
_MAX_ATTEMPTS = 5

#: Operations whose repetition repeats no effect: reads, whole-file writes,
#: ``hello`` (the image creates the marker exclusively), ``wipe``, and the
#: ``exec_*`` operations (a command id is started at most once, and reading or
#: killing it twice changes nothing). Running code with ``run_python`` or
#: ``run_bash`` is not among them, so a failure that may have happened after the
#: code ran is never retried.
_REPEATABLE_OPS = frozenset(
    {Op.HELLO, Op.READ_FILE, Op.WRITE_FILE, Op.LIST_FILES, Op.WIPE, Op.EXEC_START, Op.EXEC_READ, Op.EXEC_KILL}
)
#: Operations that hold their thread for as long as the sandbox takes: running
#: code, and an ``exec_read`` waiting for output.
_EXEC_OPS = frozenset({Op.RUN_PYTHON, Op.RUN_BASH, Op.EXEC_READ})

#: How long one ``exec_read`` waits for output before answering. Short enough
#: that a quiet command is still polled well inside any timeout, long enough
#: that a quiet command costs a request every few seconds rather than many.
_EXEC_POLL_SECONDS = 20

#: Bound on the best-effort kill of a command that is being abandoned.
_EXEC_KILL_SECONDS = 30

#: Error codes AgentCore answers with before a request reaches the sandbox, so
#: retrying them cannot run anything twice.
_NOT_DELIVERED_CODES = frozenset({"ThrottlingException", "RetryableConflictException"})
#: Error codes that leave it unknown whether the request ran.
_AMBIGUOUS_CODES = frozenset({"InternalServerException", "ServiceUnavailableException"})

#: Passes over an S3 workspace before its deletion is reported incomplete. Each
#: pass lists what is left, so an object written while the last pass ran is
#: still found.
_S3_DELETE_PASSES = 3
#: Per-key S3 delete errors worth another pass; any other fails the delete.
_S3_RETRYABLE_DELETE_CODES = frozenset({"InternalError", "ServiceUnavailable", "SlowDown", "RequestTimeout"})

#: Threads for running code. A call holds its thread until AgentCore answers --
#: up to the execution timeout -- even after the coroutine awaiting it is
#: cancelled, so these are kept apart from everything else.
_EXEC_THREADS = 32
#: Threads for every other blocking call: file operations, hello, stop, wipe, S3
#: and the control plane. Kept separate so cleanup always has somewhere to run,
#: however many executions are outstanding.
_OPS_THREADS = 16

_RUNTIME_NAME_RE = re.compile(r"[^A-Za-z0-9_]")


class SandboxOpError(RuntimeError):
    """The image reported that an operation itself failed."""

    def __init__(self, code: ErrorCode | str, message: str) -> None:
        super().__init__(f"{code}: {message}" if message else str(code))
        self.code = code


class SandboxRuntimeUnavailable(RuntimeError):
    """The AgentCore runtime does not exist yet or is not ready to serve."""


class CommandExitError(RuntimeError):
    """A streamed command ended with a non-zero exit status.

    Raised rather than reported because its callers run builds and pushes,
    where a non-zero exit is the step failing (as on E2B, whose streaming
    command raises the same way).
    """

    def __init__(self, exit_code: int) -> None:
        super().__init__(f"command exited with code {exit_code}")
        self.exit_code = exit_code


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

RuntimeKind = Literal["sandbox", "agent"]


@dataclass(frozen=True)
class RuntimeSpec:
    """One AgentCore runtime Seizu runs sandboxes on, as its settings describe it.

    Built from settings on every call, so a test (or a settings change) is
    always reflected. ``storage`` is ``"session"`` or ``"s3"`` for a workspace
    that persists between stops, or ``"none"`` for a sandbox discarded with its
    session. ``internet`` says whether a sandbox may be opened asking for
    internet access: network access is the runtime's, never a session's.
    """

    kind: RuntimeKind
    #: Settings family, for messages naming what to change.
    settings_prefix: str
    name: str
    arn: str
    qualifier: str
    manage: bool
    image: str
    role_arn: str
    subnets: tuple[str, ...]
    security_groups: tuple[str, ...]
    storage: str
    internet: bool
    idle_timeout_seconds: int
    max_lifetime_seconds: int
    description: str


def _derived_name(stem: str) -> str:
    from reporting.services.sandbox_backend import deployment_id

    return _RUNTIME_NAME_RE.sub("_", f"{stem}_{deployment_id()}")[:48]


def sandbox_runtime() -> RuntimeSpec:
    """The chat sandbox's runtime (``SANDBOX_BEDROCK_*``)."""
    from reporting import settings

    return RuntimeSpec(
        kind="sandbox",
        settings_prefix="SANDBOX_BEDROCK",
        name=settings.SANDBOX_BEDROCK_RUNTIME_NAME or _derived_name("seizu_sandbox"),
        arn=settings.SANDBOX_BEDROCK_RUNTIME_ARN,
        qualifier=settings.SANDBOX_BEDROCK_QUALIFIER,
        manage=settings.SANDBOX_BEDROCK_MANAGE_RUNTIME,
        image=settings.SANDBOX_BEDROCK_IMAGE,
        role_arn=settings.SANDBOX_BEDROCK_ROLE_ARN,
        subnets=tuple(settings.SANDBOX_BEDROCK_SUBNETS),
        security_groups=tuple(settings.SANDBOX_BEDROCK_SECURITY_GROUPS),
        storage=settings.SANDBOX_BEDROCK_STORAGE,
        # The chat sandbox's network access is decided once, for the runtime,
        # by SANDBOX_ALLOW_INTERNET; no caller may widen it per sandbox.
        internet=False,
        idle_timeout_seconds=settings.SANDBOX_SESSION_TIMEOUT_SECONDS,
        max_lifetime_seconds=settings.SANDBOX_BEDROCK_MAX_LIFETIME_SECONDS,
        description="Seizu chat sandbox (seizu-sandbox/1)",
    )


#: Idle timeout of the coding agent's sessions. Every command is polled every
#: few seconds and a running command keeps the session busy, so a session goes
#: idle only once its run has stopped using it -- a worker that died mid-run.
AGENT_IDLE_TIMEOUT_SECONDS = 900


def agent_max_lifetime_seconds() -> int:
    """Longest an agent session may live: the remediation deadline plus slack.

    E2B is given this per sandbox; AgentCore only per runtime, so it is derived
    from the same setting rather than configured twice.
    """
    from reporting import settings
    from reporting.services.sandbox_agent import SANDBOX_LIFETIME_SLACK_SECONDS

    wanted = settings.REMEDIATION_TIMEOUT_SECONDS + SANDBOX_LIFETIME_SLACK_SECONDS
    return max(AGENT_IDLE_TIMEOUT_SECONDS, min(28_800, wanted))


def agent_runtime() -> RuntimeSpec:
    """The coding agent's runtime (``SANDBOX_AGENT_BEDROCK_*``), used by remediation."""
    from reporting import settings

    return RuntimeSpec(
        kind="agent",
        settings_prefix="SANDBOX_AGENT_BEDROCK",
        name=settings.SANDBOX_AGENT_BEDROCK_RUNTIME_NAME or _derived_name("seizu_agent"),
        arn=settings.SANDBOX_AGENT_BEDROCK_RUNTIME_ARN,
        qualifier=settings.SANDBOX_AGENT_BEDROCK_QUALIFIER,
        manage=settings.SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME,
        image=settings.SANDBOX_AGENT_BEDROCK_IMAGE,
        role_arn=settings.SANDBOX_AGENT_BEDROCK_ROLE_ARN,
        subnets=tuple(settings.SANDBOX_AGENT_BEDROCK_SUBNETS),
        security_groups=tuple(settings.SANDBOX_AGENT_BEDROCK_SECURITY_GROUPS),
        # Discarded with its session: nothing in a run is worth keeping, and a
        # session a dead worker leaks then leaves no workspace behind.
        storage="none",
        # Cloning, pushing and installing dependencies is the job.
        internet=True,
        idle_timeout_seconds=AGENT_IDLE_TIMEOUT_SECONDS,
        max_lifetime_seconds=agent_max_lifetime_seconds(),
        description="Seizu coding agent sandbox (seizu-sandbox/1, exec)",
    )


def runtime_spec(kind: RuntimeKind = "sandbox") -> RuntimeSpec:
    return agent_runtime() if kind == "agent" else sandbox_runtime()


def runtime_name() -> str:
    """The chat sandbox runtime's name: configured, or derived from the deployment."""
    return sandbox_runtime().name


def storage_mode() -> str:
    """The chat sandbox runtime's storage mode."""
    from reporting import settings

    return settings.SANDBOX_BEDROCK_STORAGE


def s3_prefix() -> str:
    """Key prefix under which each session's workspace lives in ``s3`` mode."""
    from reporting import settings
    from reporting.services.sandbox_backend import deployment_id

    return (settings.SANDBOX_BEDROCK_S3_PREFIX or f"seizu-sandbox/{deployment_id()}").strip("/")


def _session_prefix(session_id: str) -> str:
    return f"{s3_prefix()}/{session_id}/"


def new_session_id() -> str:
    return f"{SESSION_ID_PREFIX}{uuid.uuid4().hex}"


def is_session_id(value: str) -> bool:
    """Whether ``value`` is a session id this provider could have created."""
    return bool(_SESSION_ID_RE.match(value or ""))


def _exec_timeout() -> int:
    """Timeout for operations that run code, inside the image."""
    from reporting import settings

    wanted = max(settings.SANDBOX_TIMEOUT_SECONDS, settings.SANDBOX_SCRIPT_TIMEOUT_SECONDS + 15)
    return max(1, min(_MAX_INVOKE_SECONDS, wanted))


# ---------------------------------------------------------------------------
# AWS clients (one per process; tests patch these functions)
# ---------------------------------------------------------------------------

_clients: dict[str, Any] = {}


def _client(service: str, *, read_timeout: int, retries: dict[str, Any] | None = None) -> Any:
    from botocore.config import Config

    from reporting import settings

    if service not in _clients:
        config = Config(
            connect_timeout=settings.AWS_CONNECT_TIMEOUT,
            read_timeout=read_timeout,
            retries=retries or {"mode": "adaptive", "max_attempts": 5},
        )
        _clients[service] = get_boto_client(service, region=settings.SANDBOX_BEDROCK_REGION or None, config=config)
    return _clients[service]


def data_client() -> Any:
    """The AgentCore data-plane client. It never retries on its own.

    The SDK would replay a call after a server error or a lost response, which
    for ``run_python`` runs the code again; :func:`_with_retries` retries only
    what cannot have run, or what is safe to repeat.
    """
    return _client(
        "bedrock-agentcore",
        read_timeout=_exec_timeout() + 60,
        retries={"mode": "standard", "total_max_attempts": 1},
    )


def control_client() -> Any:
    from reporting import settings

    return _client("bedrock-agentcore-control", read_timeout=settings.AWS_READ_TIMEOUT)


def s3_client() -> Any:
    from reporting import settings

    return _client("s3", read_timeout=settings.AWS_READ_TIMEOUT)


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", ""))
    return ""


def _http_status(exc: BaseException) -> int:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return int(response.get("ResponseMetadata", {}).get("HTTPStatusCode") or 0)
    return 0


# ---------------------------------------------------------------------------
# Blocking calls: thread pools and retries
# ---------------------------------------------------------------------------

_executors: dict[str, ThreadPoolExecutor] = {}


def _executor(kind: str) -> ThreadPoolExecutor:
    if kind not in _executors:
        size = _EXEC_THREADS if kind == "exec" else _OPS_THREADS
        _executors[kind] = ThreadPoolExecutor(max_workers=size, thread_name_prefix=f"sandbox-bedrock-{kind}")
    return _executors[kind]


async def run_blocking[T](fn: Callable[..., T], /, *args: Any, pool: str = "ops", **kwargs: Any) -> T:
    """Run a blocking call on this provider's ``"ops"`` (default) or ``"exec"`` pool.

    Like :func:`asyncio.to_thread`, but on pools of its own (the default
    executor is shared with the rest of the process), and carrying the caller's
    context variables. Cancelling a call still queued drops it; one already
    running finishes in its thread.
    """
    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    return await loop.run_in_executor(_executor(pool), functools.partial(context.run, fn, *args, **kwargs))


def _retry_kind(exc: BaseException) -> str:
    """``"not_delivered"``, ``"ambiguous"`` or ``""`` (not worth retrying)."""
    code = _error_code(exc)
    if code in _NOT_DELIVERED_CODES or isinstance(exc, (EndpointConnectionError, ConnectTimeoutError)):
        return "not_delivered"
    if (
        code in _AMBIGUOUS_CODES
        or _http_status(exc) >= 500
        or isinstance(exc, (ReadTimeoutError, ConnectionClosedError))
    ):
        return "ambiguous"
    return ""


async def _with_retries[T](call: Callable[[], T], *, repeatable: bool, pool: str, what: str) -> T:
    """``call()`` on ``pool``, retried only where that cannot repeat its effect.

    A provisioning conflict (a new or restarting session) is retried until
    :data:`_PROVISION_RETRY_SECONDS`; throttling and a connection that never
    opened up to :data:`_MAX_ATTEMPTS` times; a server error, timeout or lost
    response the same, but only when ``repeatable``.
    """
    provisioning_deadline = time.monotonic() + _PROVISION_RETRY_SECONDS
    attempt = 0
    delay = 0.5
    while True:
        attempt += 1
        try:
            return await run_blocking(call, pool=pool)
        except Exception as exc:
            kind = _retry_kind(exc)
            if _error_code(exc) == "RetryableConflictException":
                retry = time.monotonic() < provisioning_deadline
            else:
                retry = (kind == "not_delivered" or (kind == "ambiguous" and repeatable)) and attempt < _MAX_ATTEMPTS
            if not retry:
                raise
            logger.info("retrying %s after %s (attempt %d)", what, _error_code(exc) or type(exc).__name__, attempt)
            await asyncio.sleep(delay * random.uniform(0.5, 1.0))  # noqa: S311 -- backoff jitter
            delay = min(delay * 2, 5.0)


# ---------------------------------------------------------------------------
# Runtime lookup
# ---------------------------------------------------------------------------


@dataclass
class _ResolvedRuntime:
    arn: str | None = None
    version: str = ""
    checked_at: float = 0.0


#: What each runtime resolved to in this process, by :attr:`RuntimeSpec.kind`.
_resolved: dict[str, _ResolvedRuntime] = {}

#: How long an operator-managed runtime's check is trusted. Its endpoint can be
#: moved to another version at any time, so the check is repeated.
_OPERATOR_RECHECK_SECONDS = 300.0


def find_runtime(spec: RuntimeSpec | None = None) -> dict[str, Any] | None:
    """The summary of the runtime ``spec`` names (the chat sandbox's by default), or ``None``. Blocking."""
    name = (spec or sandbox_runtime()).name
    paginator = control_client().get_paginator("list_agent_runtimes")
    for page in paginator.paginate():
        for runtime in page.get("agentRuntimes", []):
            if runtime.get("agentRuntimeName") == name:
                return dict(runtime)
    return None


async def resolve_runtime_arn(spec: RuntimeSpec | None = None) -> str:
    """The ARN of a READY runtime (the chat sandbox's by default), looked up once per process.

    Never creates or changes the runtime: that is the Temporal worker's job
    (:func:`sandbox_bedrock_runtime.reconcile_runtime`). Until the runtime is
    READY every open fails with :class:`SandboxRuntimeUnavailable`, which callers
    already treat as "no sandbox". Only a READY answer is cached.

    With ``<prefix>_MANAGE_RUNTIME=false`` the runtime is checked rather than
    merely found (:func:`_resolve_operator_runtime_arn`).
    """
    spec = spec or sandbox_runtime()
    if not spec.manage:
        return await _resolve_operator_runtime_arn(spec)
    cached = _resolved.setdefault(spec.kind, _ResolvedRuntime())
    if cached.arn:
        return cached.arn
    runtime = await run_blocking(find_runtime, spec)
    if runtime is None:
        raise SandboxRuntimeUnavailable(
            f"sandbox runtime {spec.name!r} does not exist yet; the Temporal worker creates it at startup "
            f"when {spec.settings_prefix}_MANAGE_RUNTIME is true"
        )
    status = runtime.get("status", "")
    if status != "READY":
        raise SandboxRuntimeUnavailable(f"sandbox runtime {spec.name!r} is {status or 'not ready'}")
    cached.arn = str(runtime["agentRuntimeArn"])
    return cached.arn


async def _resolve_operator_runtime_arn(spec: RuntimeSpec) -> str:
    """The ARN of an operator-managed runtime whose live version passed its check.

    The answer is re-checked every :data:`_OPERATOR_RECHECK_SECONDS`. A check
    that finds the version unusable drops the cached answer, so sandboxes stop
    until it is fixed; a check that cannot reach AWS keeps the last good answer.
    """
    from reporting.services import sandbox_bedrock_runtime

    cached = _resolved.setdefault(spec.kind, _ResolvedRuntime())
    if cached.arn and time.monotonic() - cached.checked_at < _OPERATOR_RECHECK_SECONDS:
        return cached.arn
    try:
        arn, version, warnings = await sandbox_bedrock_runtime.check_operator_runtime(spec)
    except SandboxRuntimeUnavailable:
        cached.arn, cached.version = None, ""
        raise
    except Exception:
        if cached.arn is None:
            raise
        logger.warning("could not re-check the sandbox runtime; keeping version %s", cached.version, exc_info=True)
        cached.checked_at = time.monotonic()
        return cached.arn
    if version != cached.version:
        logger.info("Sandbox runtime ready", extra={"runtime": arn, "runtime_version": version})
        for warning in warnings:
            logger.warning("sandbox runtime %s version %s: %s", arn, version, warning)
    cached.arn, cached.version, cached.checked_at = arn, version, time.monotonic()
    return cached.arn


def _reset_runtime_cache() -> None:
    _resolved.clear()
    _clients.clear()


# ---------------------------------------------------------------------------
# Protocol transport
# ---------------------------------------------------------------------------


def _qualifier(qualifier: str | None) -> str:
    """``qualifier``, or the chat sandbox runtime's endpoint when none is given."""
    from reporting import settings

    return qualifier or settings.SANDBOX_BEDROCK_QUALIFIER


def _invoke_sync(
    arn: str, session_id: str, op: Op, args: dict[str, Any], timeout_seconds: int, qualifier: str | None = None
) -> dict[str, Any]:
    request = SandboxRequest(op=op, args=args, timeout_seconds=timeout_seconds)
    response = data_client().invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=session_id,
        qualifier=_qualifier(qualifier),
        contentType="application/json",
        accept="application/json",
        payload=request.model_dump_json().encode(),
    )
    body = response["response"]
    raw = body.read() if hasattr(body, "read") else body
    try:
        parsed = SandboxResponse.model_validate(json.loads(raw))
    except Exception as exc:
        raise SandboxOpError(ErrorCode.INTERNAL, f"sandbox image returned an invalid response to {op.value}") from exc
    if not parsed.ok:
        error = parsed.error
        raise SandboxOpError(error.code if error else ErrorCode.INTERNAL, error.message if error else "")
    return parsed.result or {}


async def _invoke(
    arn: str, session_id: str, op: Op, args: dict[str, Any], timeout_seconds: int, qualifier: str | None = None
) -> dict[str, Any]:
    """One protocol operation, retried as :func:`_with_retries` allows for ``op``.

    Code runs on the ``"exec"`` pool, everything else on ``"ops"``. Every call
    absorbs the 409 a session answers while it starts, so an operation on a
    stopped session (``wipe`` during deletion, say) needs no ``hello`` first.
    """
    return await _with_retries(
        functools.partial(_invoke_sync, arn, session_id, op, args, timeout_seconds, qualifier),
        repeatable=op in _REPEATABLE_OPS,
        pool="exec" if op in _EXEC_OPS else "ops",
        what=f"sandbox {op.value}",
    )


async def _hello(
    arn: str, session_id: str, *, create_marker: SandboxMarker | None = None, spec: RuntimeSpec | None = None
) -> HelloResult:
    """``hello``: the first call any session sees, so the one that absorbs provisioning.

    Once it returns, concurrent calls from a distributed batch land on a
    running microVM.
    """
    spec = spec or sandbox_runtime()
    args: dict[str, Any] = {}
    if create_marker is not None:
        args["create_marker"] = create_marker.model_dump()
    result = HelloResult.model_validate(
        await _invoke(arn, session_id, Op.HELLO, args, _FILE_OP_TIMEOUT_SECONDS, spec.qualifier)
    )
    if PROTOCOL_VERSION not in result.protocol_versions:
        raise SandboxOpError(
            ErrorCode.UNSUPPORTED_PROTOCOL,
            f"sandbox image speaks protocol versions {result.protocol_versions}, Seizu needs {PROTOCOL_VERSION}",
        )
    expected = "object" if spec.storage == "s3" else "posix"
    if result.storage_semantics != expected:
        logger.warning(
            "sandbox image reports %s storage semantics; %s storage %s implies %s",
            result.storage_semantics,
            spec.settings_prefix,
            spec.storage,
            expected,
        )
    return result


async def stop_session(arn: str, session_id: str, qualifier: str | None = None) -> None:
    """Stop a session, flushing its workspace. Already stopped is success."""

    def _stop() -> None:
        try:
            data_client().stop_runtime_session(
                agentRuntimeArn=arn,
                runtimeSessionId=session_id,
                qualifier=_qualifier(qualifier),
            )
        except Exception as exc:
            if _error_code(exc) == "ResourceNotFoundException":
                return
            raise

    await _with_retries(_stop, repeatable=True, pool="ops", what="stopping a sandbox session")


# ---------------------------------------------------------------------------
# Output rendering (shared strings with the E2B backend)
# ---------------------------------------------------------------------------


def _render_python(result: RunPythonResult) -> str:
    from reporting.services.sandbox_backend import python_output

    rendered = python_output(
        result.stdout,
        result.stderr,
        result.text,
        error_name=result.error.name if result.error else "",
        error_value=result.error.value if result.error else "",
        error_traceback=result.error.traceback if result.error else "",
    )
    if result.restarted:
        rendered += (
            "\nThe Python interpreter was restarted because this code ran too long; variables defined "
            "earlier are gone. Files are unaffected."
        )
    return rendered


_BASH_TIMEOUT_MESSAGE = (
    "The command was stopped for running too long. Nothing it may have printed was kept. "
    "Try a narrower command, or run it in the background and read its output from a file."
)


# ---------------------------------------------------------------------------
# The backend
# ---------------------------------------------------------------------------


class BedrockSandboxBackend:
    """:class:`SandboxBackend` over one AgentCore runtime session."""

    def __init__(
        self,
        arn: str,
        session_id: str,
        *,
        spec: RuntimeSpec | None = None,
        capabilities: frozenset[str] = frozenset(),
    ) -> None:
        self._arn = arn
        self._session_id = session_id
        self._spec = spec or sandbox_runtime()
        #: What the image said it implements, in this session's ``hello``.
        self.capabilities = capabilities

    async def _call(self, op: Op, args: dict[str, Any], timeout_seconds: int) -> dict[str, Any]:
        return await _invoke(self._arn, self._session_id, op, args, timeout_seconds, self._spec.qualifier)

    async def run_python(self, code: str) -> str:
        try:
            raw = await self._call(Op.RUN_PYTHON, {"code": code}, _exec_timeout())
        except SandboxOpError as exc:
            if exc.code == ErrorCode.TIMEOUT:
                return _render_python(RunPythonResult(restarted=True))
            raise
        return _render_python(RunPythonResult.model_validate(raw))

    async def run_bash(self, cmd: str) -> str:
        """Run a shell command, reporting a non-zero exit or a timeout as text (see the E2B backend)."""
        from reporting.services.sandbox_backend import bash_output

        try:
            raw = await self._call(Op.RUN_BASH, {"command": cmd}, _exec_timeout())
        except SandboxOpError as exc:
            if exc.code == ErrorCode.TIMEOUT:
                return _BASH_TIMEOUT_MESSAGE
            raise
        result = RunBashResult.model_validate(raw)
        if result.timed_out:
            return _BASH_TIMEOUT_MESSAGE
        return bash_output(result.stdout, result.stderr, result.exit_code)

    async def read_file(self, path: str) -> str:
        raw = await self._call(Op.READ_FILE, {"path": path}, _FILE_OP_TIMEOUT_SECONDS)
        result = ReadFileResult.model_validate(raw)
        return base64.b64decode(result.content_b64).decode(errors="replace")

    async def write_file(self, path: str, content: str) -> str:
        encoded = base64.b64encode(content.encode()).decode()
        raw = await self._call(Op.WRITE_FILE, {"path": path, "content_b64": encoded}, _FILE_OP_TIMEOUT_SECONDS)
        WriteFileResult.model_validate(raw)
        return f"Wrote {len(content)} bytes to {path}"

    async def list_files(self, path: str = "/") -> str:
        raw = await self._call(Op.LIST_FILES, {"path": path}, _FILE_OP_TIMEOUT_SECONDS)
        entries = ListFilesResult.model_validate(raw).entries
        lines = [f"{'d' if e.type == 'dir' else 'f'}  {e.name}" for e in entries]
        return "\n".join(lines) if lines else "(empty)"

    async def run_bash_streaming(
        self,
        cmd: str,
        *,
        timeout_seconds: int,
        on_output: Callable[[str], None],
        envs: dict[str, str] | None = None,
    ) -> str:
        """Run a long command through the image's ``exec`` operations.

        One ``InvokeAgentRuntime`` cannot outlast AgentCore's request limit, so
        the command is started detached and its output read back by offset,
        each read waiting a while for more: a run is as long as the timeout
        allows, ``on_output`` sees output as it arrives, and ``envs`` reach this
        command only. A non-zero exit raises :class:`CommandExitError`; running
        past ``timeout_seconds`` kills the command and raises ``TimeoutError``.
        """
        if EXEC_CAPABILITY not in self.capabilities:
            raise SandboxOpError(
                ErrorCode.UNSUPPORTED_OP,
                f"the sandbox image behind runtime {self._spec.name!r} does not list the {EXEC_CAPABILITY!r} "
                "capability, which long-running commands need",
            )
        command_id = uuid.uuid4().hex
        chunks: list[str] = []
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        def _emit(text: str) -> None:
            if text:
                chunks.append(text)
                on_output(text)

        async def _drive() -> int:
            start_args = {"id": command_id, "command": cmd, "env": dict(envs or {})}
            ExecStartResult.model_validate(await self._call(Op.EXEC_START, start_args, _FILE_OP_TIMEOUT_SECONDS))
            offset = 0
            while True:
                read_args = {"id": command_id, "offset": offset, "wait_seconds": _EXEC_POLL_SECONDS}
                raw = await self._call(Op.EXEC_READ, read_args, _EXEC_POLL_SECONDS + _FILE_OP_TIMEOUT_SECONDS)
                result = ExecReadResult.model_validate(raw)
                _emit(decoder.decode(base64.b64decode(result.output_b64)))
                offset = result.next_offset
                if result.done:
                    _emit(decoder.decode(b"", final=True))
                    if result.exit_code is None:
                        # Never read as success: a step whose outcome is unknown has not passed.
                        raise SandboxOpError(ErrorCode.INTERNAL, "sandbox image ended a command with no exit code")
                    return result.exit_code

        finished = False
        try:
            exit_code = await asyncio.wait_for(_drive(), timeout=timeout_seconds)
            finished = True
        finally:
            # Release the command's output, and on any way out but a clean
            # finish stop the command itself: the session may well outlive it.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    self._call(Op.EXEC_KILL, {"id": command_id}, _FILE_OP_TIMEOUT_SECONDS),
                    timeout=_EXEC_KILL_SECONDS,
                )
            if not finished:
                logger.info("abandoned sandbox command in %s", self._session_id)
        if exit_code != 0:
            raise CommandExitError(exit_code)
        return "".join(chunks)

    async def get_host(self, port: int) -> str:
        raise NotImplementedError("the bedrock sandbox provider does not expose sandbox ports")

    async def get_traffic_access_token(self) -> str:
        return ""

    @property
    def sandbox_id(self) -> str:
        return self._session_id


# ---------------------------------------------------------------------------
# Destruction, listing (account-wide helpers)
# ---------------------------------------------------------------------------


def _list_keys_sync(client: Any, bucket: str, prefix: str) -> list[str]:
    keys: list[str] = []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        keys.extend(obj["Key"] for obj in page.get("Contents", []))
    return keys


def _delete_s3_prefix_sync(prefix: str) -> None:
    """Delete every object under ``prefix``, the marker last.

    Raises unless everything is gone. The marker is how the orphan sweep finds a
    workspace, so it is deleted only once a listing shows nothing else left: a
    delete that fails part-way leaves the workspace findable and the delete
    retryable. S3 reports per-key failures in the response, not as an error.
    """
    from reporting import settings

    client = s3_client()
    bucket = settings.SANDBOX_BEDROCK_S3_BUCKET
    marker = f"{prefix}{MARKER_FILENAME}"
    for attempt in range(_S3_DELETE_PASSES + 1):
        keys = [key for key in _list_keys_sync(client, bucket, prefix) if key != marker]
        if not keys:
            break
        if attempt == _S3_DELETE_PASSES:
            raise RuntimeError(f"{len(keys)} object(s) remain under {prefix} after {_S3_DELETE_PASSES} delete passes")
        errors: list[dict[str, Any]] = []
        for start in range(0, len(keys), 1000):  # delete_objects takes at most 1000 keys
            batch = keys[start : start + 1000]
            response = client.delete_objects(
                Bucket=bucket, Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True}
            )
            errors.extend(response.get("Errors") or [])
        fatal = [error for error in errors if error.get("Code") not in _S3_RETRYABLE_DELETE_CODES]
        if fatal:
            first = fatal[0]
            raise RuntimeError(
                f"could not delete {len(errors)} object(s) under {prefix}: "
                f"{first.get('Key', '')}: {first.get('Code', '')} {first.get('Message', '')}".rstrip()
            )
        if errors:
            time.sleep(0.5 * 2**attempt)
    client.delete_object(Bucket=bucket, Key=marker)


async def destroy_session(arn: str, session_id: str, spec: RuntimeSpec | None = None) -> None:
    """Stop a session, then delete its workspace. Raises if either fails.

    Stopping first ends every process that could still write to the workspace;
    a stop that fails deletes nothing, so the whole destroy stays retryable (and
    in ``s3`` mode the orphan sweep still finds the workspace by its marker).
    Neither storage mode has a provider-side delete: an S3 workspace is deleted
    by its prefix here; session storage is erased from inside the session, which
    is therefore started again -- with nothing else running in it -- wiped and
    stopped. A runtime with no storage keeps nothing once stopped.
    """
    spec = spec or sandbox_runtime()
    await stop_session(arn, session_id, spec.qualifier)
    if spec.storage == "none":
        return
    if spec.storage == "s3":
        await run_blocking(_delete_s3_prefix_sync, _session_prefix(session_id))
        return
    WipeResult.model_validate(await _invoke(arn, session_id, Op.WIPE, {}, _FILE_OP_TIMEOUT_SECONDS, spec.qualifier))
    await stop_session(arn, session_id, spec.qualifier)


async def kill_bedrock_sandbox(sandbox_id: str) -> None:
    """Destroy a sandbox by id. Raises whatever the provider raises."""
    if not is_session_id(sandbox_id):
        # Not something this provider created (an E2B id from before a switch):
        # there is nothing here to delete.
        return
    await destroy_session(await resolve_runtime_arn(), sandbox_id)


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _read_marker_sync(session_id: str) -> SandboxMarker | None:
    from reporting import settings

    try:
        obj = s3_client().get_object(
            Bucket=settings.SANDBOX_BEDROCK_S3_BUCKET, Key=f"{_session_prefix(session_id)}{MARKER_FILENAME}"
        )
    except Exception as exc:
        if _error_code(exc) in {"NoSuchKey", "404", "NotFound"}:
            return None
        raise
    try:
        return SandboxMarker.model_validate(json.loads(obj["Body"].read()))
    except Exception:
        return None


def _list_sandboxes_sync(all_owners: bool) -> list[Any]:
    from reporting import settings
    from reporting.services.sandbox_backend import SandboxSnapshot, deployment_id

    client = s3_client()
    base = f"{s3_prefix()}/"
    snapshots: list[SandboxSnapshot] = []
    paginator = client.get_paginator("list_objects_v2")
    pages = 0
    for page in paginator.paginate(Bucket=settings.SANDBOX_BEDROCK_S3_BUCKET, Prefix=base, Delimiter="/"):
        if pages >= _MAX_LIST_PAGES:
            logger.warning("stopped listing sandboxes after %d pages; some were not seen", pages)
            break
        pages += 1
        for common in page.get("CommonPrefixes", []):
            session_id = str(common.get("Prefix", ""))[len(base) :].strip("/")
            if not is_session_id(session_id):
                continue
            marker = _read_marker_sync(session_id)
            owner = marker.deployment if marker else ""
            if not all_owners and owner != deployment_id():
                continue
            snapshots.append(
                SandboxSnapshot(
                    sandbox_id=session_id,
                    owner=owner,
                    purpose=marker.purpose if marker else "",
                    thread=marker.thread if marker else "",
                    started_at=_parse_time(marker.created_at) if marker else None,
                )
            )
    return snapshots


async def list_bedrock_sandboxes(*, all_owners: bool = False) -> list[Any]:
    """Every sandbox workspace this deployment can see, as ``SandboxSnapshot``s.

    Session storage cannot be listed -- AgentCore has no session listing -- so in
    ``session`` mode this is empty and workspaces expire on the provider's
    schedule. In ``s3`` mode each workspace prefix is read through its marker.
    """
    if storage_mode() != "s3":
        return []
    return await run_blocking(_list_sandboxes_sync, all_owners)


async def bedrock_sandbox_is_paused(sandbox_id: str) -> bool:
    """Whether a listed workspace is still there to reap (``s3`` mode only).

    An AgentCore session cannot be inspected, so "paused" here means the
    workspace still exists; the reaper's own rule -- no live chat session owns
    it -- is what makes a kill safe. Anything uninspectable reports ``False``.
    """
    if storage_mode() != "s3" or not is_session_id(sandbox_id):
        return False
    try:
        return await run_blocking(_read_marker_sync, sandbox_id) is not None
    except Exception:
        logger.info("could not read sandbox %s marker; leaving it alone", sandbox_id, exc_info=True)
        return False


# ---------------------------------------------------------------------------
# open
# ---------------------------------------------------------------------------


@asynccontextmanager
async def open_bedrock_backend(
    *,
    allow_internet: bool | None = None,
    timeout_seconds: int | None = None,
    template: str | None = None,
    allow_public_traffic: bool = False,
    resume_sandbox_id: str | None = None,
    suspend_on_exit: bool | Callable[[], bool] = False,
    on_teardown: Callable[[bool], None] | None = None,
    purpose: str = "sandbox",
    thread: str = "",
    create_if_missing: bool = True,
    detach_on_exit: bool = False,
    runtime: RuntimeKind = "sandbox",
) -> AsyncIterator[BedrockSandboxBackend]:
    """Open (or resume, or attach to) an AgentCore sandbox session.

    Same contract as :func:`sandbox_backend.open_backend`, on the runtime
    ``runtime`` names: the chat sandbox's, or the coding agent's. Network access
    is a property of the runtime, not of a session, so asking for internet
    access on a runtime that does not have it is refused rather than silently
    ignored; ``template``, ``allow_public_traffic`` and ``timeout_seconds`` have
    no per-session equivalent and are ignored (the image is the runtime's, and
    the session lifetime its lifecycle configuration).
    """
    from reporting.services.sandbox_backend import deployment_id

    spec = runtime_spec(runtime)
    if allow_internet and not spec.internet:
        raise RuntimeError(
            "the bedrock sandbox provider cannot grant internet access per sandbox; it is set by the "
            "runtime's network configuration"
        )
    if template or allow_public_traffic or timeout_seconds is not None:
        logger.debug(
            "bedrock sandbox ignores template=%r allow_public_traffic=%r timeout_seconds=%r",
            template,
            allow_public_traffic,
            timeout_seconds,
        )

    arn = await resolve_runtime_arn(spec)
    session_id = ""
    hello: HelloResult | None = None
    if resume_sandbox_id:
        if is_session_id(resume_sandbox_id):
            hello = await _hello(arn, resume_sandbox_id, spec=spec)
            if hello.marker is not None:
                session_id = resume_sandbox_id
            else:
                logger.info("sandbox %s has no workspace any more; creating a new one", resume_sandbox_id)
                try:
                    await stop_session(arn, resume_sandbox_id, spec.qualifier)
                except Exception:
                    logger.info("could not stop emptied sandbox %s", resume_sandbox_id, exc_info=True)
        else:
            logger.info("sandbox %r was not created by this provider; creating a new one", resume_sandbox_id)
        if not session_id and not create_if_missing:
            raise RuntimeError(f"sandbox {resume_sandbox_id} is gone")
    if not session_id:
        if not create_if_missing:
            raise RuntimeError("no sandbox to attach to")
        session_id = new_session_id()
        marker = SandboxMarker(
            deployment=deployment_id(),
            purpose=purpose,
            thread=thread,
            created_at=datetime.now(UTC).isoformat(),
        )
        hello = await _hello(arn, session_id, create_marker=marker, spec=spec)
        if hello.marker is None:
            raise SandboxOpError(ErrorCode.INTERNAL, "sandbox image did not write the session marker")

    assert hello is not None  # every path to here has said hello to session_id
    suspended = False
    try:
        yield BedrockSandboxBackend(arn, session_id, spec=spec, capabilities=frozenset(hello.capabilities))
    finally:
        if detach_on_exit:
            # Someone else's session (SBX-015): the owner suspends it.
            pass
        elif suspend_on_exit() if callable(suspend_on_exit) else suspend_on_exit:
            try:
                await stop_session(arn, session_id, spec.qualifier)
                suspended = True
            except Exception:
                logger.warning("could not suspend sandbox %s; destroying it", session_id, exc_info=True)
                await destroy_session(arn, session_id, spec)
        else:
            await destroy_session(arn, session_id, spec)
        if on_teardown is not None:
            on_teardown(suspended)
