"""The ``seizu-sandbox/1`` protocol: what a sandbox image must serve.

A provider that runs a container Seizu does not build (Amazon Bedrock AgentCore
Runtime) reaches it through this protocol: one JSON request per operation,
``POST /invocations``, one JSON response back. These models are the single
source of truth for it -- ``python -m reporting.schema.cli export-sandbox-protocol``
renders them as the JSON Schema an image repository builds against, and
``scripts/sandbox_image_conformance.py`` checks an image against the same
contract. The normative prose (environment, ``/ping``, versioning) is
``docs/root/dev/sandbox-image-protocol.md``.

Compatibility rules:

- Responses are parsed leniently: an image may add fields, and Seizu ignores
  what it does not know. Requests are the same in the other direction -- an
  image must ignore request fields it does not know.
- Anything that would break an existing client is a new protocol version,
  announced in :class:`HelloResult.protocol_versions`. Seizu refuses an image
  that does not list :data:`PROTOCOL_VERSION`.
"""

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

#: The protocol identifier every request carries.
PROTOCOL = "seizu-sandbox/1"

#: The protocol version this client speaks; an image must list it in ``hello``.
PROTOCOL_VERSION = 1

#: File, relative to ``$HOME``, holding the :class:`SandboxMarker` as JSON.
#: Written by ``hello`` when asked, read back by every later ``hello``; its
#: absence on a sandbox Seizu created means the storage behind it was lost.
MARKER_FILENAME = ".seizu-sandbox"

#: Where the image's persistent storage is mounted, and where ``$HOME`` must
#: resolve to. Fixed rather than negotiated: every path Seizu writes is under
#: ``/home/user``, and this is what makes those paths persistent.
WORKSPACE_MOUNT = "/mnt/workspace"
HOME = "/home/user"

#: Capability an image lists in ``hello`` when it implements the ``exec_*``
#: operations: commands that outlive the request starting them, read back
#: incrementally, each with an environment of its own. The coding-agent
#: workflows need it; the chat sandbox does not.
EXEC_CAPABILITY = "exec"

#: Shape of a command id: chosen by Seizu, unique per sandbox.
EXEC_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Op(StrEnum):
    """Every operation an image must implement."""

    HELLO = "hello"
    RUN_PYTHON = "run_python"
    RUN_BASH = "run_bash"
    READ_FILE = "read_file"
    WRITE_FILE = "write_file"
    LIST_FILES = "list_files"
    WIPE = "wipe"
    # Only an image listing EXEC_CAPABILITY implements these.
    EXEC_START = "exec_start"
    EXEC_READ = "exec_read"
    EXEC_KILL = "exec_kill"


class ErrorCode(StrEnum):
    """Why an operation failed, as opposed to what the code it ran printed.

    A Python exception or a non-zero shell exit is a *successful* operation
    reporting an outcome; these codes are for the operation itself failing.
    """

    UNSUPPORTED_PROTOCOL = "unsupported_protocol"
    UNSUPPORTED_OP = "unsupported_op"
    INVALID_ARGS = "invalid_args"
    NOT_FOUND = "not_found"
    TIMEOUT = "timeout"
    INTERNAL = "internal"


class SandboxMarker(_Lenient):
    """Who created a sandbox and for what. Written once, at creation.

    ``created_at`` is supplied by Seizu, never generated in the image: a
    snapshotted container restores the same clock reading into every session.
    """

    deployment: str = Field(description="SEIZU_DEPLOYMENT_ID of the installation that created the sandbox.")
    purpose: str = Field(default="", description="What the sandbox is for; diagnostics only.")
    thread: str = Field(default="", description="Namespaced chat thread (user:<id>:thread:<id>), or empty.")
    created_at: str = Field(description="ISO 8601 UTC timestamp of creation.")


class HelloArgs(_Lenient):
    create_marker: SandboxMarker | None = Field(
        default=None,
        description="Write this marker if none exists yet. An existing marker is never overwritten.",
    )


class HelloResult(_Lenient):
    protocol_versions: list[int] = Field(description="Every protocol version the image speaks.")
    capabilities: list[str] = Field(
        default_factory=list,
        description=f"Optional features the image implements. v1 defines one: {EXEC_CAPABILITY!r} (the exec_* ops).",
    )
    home: str = Field(description="The resolved $HOME. Must be inside the workspace mount.")
    storage_semantics: Literal["posix", "object"] = Field(
        default="posix",
        description=(
            "'object' when the workspace is an object-store mount that cannot append, edit in place, "
            "rename or symlink; 'posix' otherwise."
        ),
    )
    marker: SandboxMarker | None = Field(description="The marker after this call, or null if none exists.")


class RunPythonArgs(_Lenient):
    code: str


class PythonError(_Lenient):
    name: str
    value: str = ""
    traceback: str = ""


class RunPythonResult(_Lenient):
    stdout: str = ""
    stderr: str = ""
    text: str = Field(default="", description="repr() of a trailing expression, as a notebook cell shows it.")
    error: PythonError | None = None
    restarted: bool = Field(
        default=False,
        description="True when the interpreter was restarted by this call (timeout), losing its state.",
    )


class RunBashArgs(_Lenient):
    command: str
    cwd: str | None = Field(default=None, description="Working directory; $HOME when omitted.")


class RunBashResult(_Lenient):
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    timed_out: bool = False


class ReadFileArgs(_Lenient):
    path: str


class ReadFileResult(_Lenient):
    content_b64: str
    size: int


class WriteFileArgs(_Lenient):
    path: str
    content_b64: str


class WriteFileResult(_Lenient):
    size: int


class ListFilesArgs(_Lenient):
    path: str


class FileEntry(_Lenient):
    name: str
    type: Literal["file", "dir"]


class ListFilesResult(_Lenient):
    entries: list[FileEntry]


class WipeArgs(_Lenient):
    pass


class WipeResult(_Lenient):
    removed: int = Field(default=0, description="Top-level entries removed from the workspace.")


class ExecStartArgs(_Lenient):
    id: str = Field(
        pattern=EXEC_ID_PATTERN,
        description="Seizu's id for the command. Starting an id that already exists starts nothing.",
    )
    command: str = Field(description="Run as `bash -c`, in a process group of its own, stdin from /dev/null.")
    cwd: str | None = Field(default=None, description="Working directory; $HOME when omitted.")
    env: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Added to the image's environment for this command only. May hold credentials: never log it, "
            "and keep none of it once the process has started."
        ),
    )


class ExecStartResult(_Lenient):
    started: bool = Field(description="False when a command with this id already existed, which is left as it is.")


class ExecReadArgs(_Lenient):
    id: str = Field(pattern=EXEC_ID_PATTERN)
    offset: int = Field(default=0, ge=0, description="Byte offset into the command's output to read from.")
    wait_seconds: int = Field(
        default=0,
        ge=0,
        description="Wait up to this long for output past `offset`, or for the command to end, before answering.",
    )


class ExecReadResult(_Lenient):
    output_b64: str = Field(
        default="",
        description="The command's interleaved stdout and stderr from `offset` on, base64-encoded; may be partial.",
    )
    next_offset: int = Field(description="Offset to read from next: `offset` plus the bytes returned.")
    done: bool = Field(description="True once the command has exited and every byte of its output has been returned.")
    exit_code: int | None = Field(default=None, description="The command's exit status, once `done`.")


class ExecKillArgs(_Lenient):
    id: str = Field(pattern=EXEC_ID_PATTERN)


class ExecKillResult(_Lenient):
    killed: bool = Field(description="True when the command was still running and has been killed.")


#: Argument and result model for each operation.
OPS: dict[Op, tuple[type[BaseModel], type[BaseModel]]] = {
    Op.HELLO: (HelloArgs, HelloResult),
    Op.RUN_PYTHON: (RunPythonArgs, RunPythonResult),
    Op.RUN_BASH: (RunBashArgs, RunBashResult),
    Op.READ_FILE: (ReadFileArgs, ReadFileResult),
    Op.WRITE_FILE: (WriteFileArgs, WriteFileResult),
    Op.LIST_FILES: (ListFilesArgs, ListFilesResult),
    Op.WIPE: (WipeArgs, WipeResult),
    Op.EXEC_START: (ExecStartArgs, ExecStartResult),
    Op.EXEC_READ: (ExecReadArgs, ExecReadResult),
    Op.EXEC_KILL: (ExecKillArgs, ExecKillResult),
}


class SandboxRequest(_Lenient):
    protocol: Literal["seizu-sandbox/1"] = "seizu-sandbox/1"
    op: Op
    args: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: int = Field(gt=0, description="How long the operation may run inside the image.")


class SandboxError(_Lenient):
    code: ErrorCode
    message: str = ""


class SandboxResponse(_Lenient):
    ok: bool
    result: dict[str, Any] | None = None
    error: SandboxError | None = None


def json_schema() -> dict[str, Any]:
    """The whole protocol as one JSON Schema document, for image repositories."""
    defs: dict[str, Any] = {}

    def _ref(model: type[BaseModel]) -> dict[str, str]:
        schema = model.model_json_schema(ref_template="#/$defs/{model}")
        defs.update(schema.pop("$defs", {}))
        defs[model.__name__] = schema
        return {"$ref": f"#/$defs/{model.__name__}"}

    ops = {op.value: {"args": _ref(args), "result": _ref(result)} for op, (args, result) in OPS.items()}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": PROTOCOL,
        "description": (
            "Request/response contract for a Seizu sandbox image. See docs/root/dev/sandbox-image-protocol.md."
        ),
        "x-seizu-protocol-version": PROTOCOL_VERSION,
        "x-seizu-marker-file": MARKER_FILENAME,
        "x-seizu-home": HOME,
        "x-seizu-workspace-mount": WORKSPACE_MOUNT,
        "x-seizu-ops": ops,
        "oneOf": [_ref(SandboxRequest), _ref(SandboxResponse)],
        "$defs": defs,
    }
