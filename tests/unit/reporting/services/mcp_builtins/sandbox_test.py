"""Tests for the ``sandbox`` MCP built-ins and the backends behind them."""

import contextlib
import io
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reporting.authnz import CurrentUser
from reporting.authnz.permissions import ALL_PERMISSIONS, Permission
from reporting.schema.report_config import User
from reporting.services.mcp_builtins import sandbox as sandbox_module
from reporting.services.mcp_builtins.sandbox import SandboxBackend
from reporting.services.payload_bounds import json_size_bytes
from reporting.services.result_limits import TEXT_TRUNCATION_MARKER
from reporting.services.sandbox_backend import _E2BSandboxBackend, open_backend

_NOW = "2024-01-01T00:00:00+00:00"


def _current_user() -> CurrentUser:
    return CurrentUser(
        user=User(
            user_id="u1",
            sub="u1",
            iss="dev",
            email="u1@example.com",
            display_name="u1",
            created_at=_NOW,
            last_login=_NOW,
        ),
        jwt_claims={},
        permissions=ALL_PERMISSIONS,
    )


def _make_fake_backend() -> MagicMock:
    """Return a mock that satisfies the SandboxBackend protocol."""
    backend = MagicMock()
    backend.run_python = AsyncMock(return_value="hello world")
    backend.run_bash = AsyncMock(return_value="")
    backend.read_file = AsyncMock(return_value="file content")
    backend.write_file = AsyncMock(return_value="Wrote 12 bytes to /tmp/test.txt")
    backend.list_files = AsyncMock(return_value="")
    backend.run_bash_streaming = AsyncMock(return_value="")
    backend.get_host = AsyncMock(return_value="host")
    backend.get_traffic_access_token = AsyncMock(return_value="")
    # Assigned rather than left to MagicMock's auto-attributes: the protocol
    # check reads members with getattr_static, which only sees what was set.
    backend.sandbox_id = "sandbox-test"
    return backend


# ---------------------------------------------------------------------------
# SandboxBackend protocol
# ---------------------------------------------------------------------------


def test_fake_backend_satisfies_protocol() -> None:
    """The mock backend should be recognised as a SandboxBackend at runtime."""
    assert isinstance(_make_fake_backend(), SandboxBackend)


# ---------------------------------------------------------------------------
# _E2BSandboxBackend.run_python — stdout/stderr capture
# ---------------------------------------------------------------------------


def _make_execution(*, stdout: list[str], stderr: list[str], text: str | None = None, error: Any = None) -> MagicMock:
    logs = MagicMock()
    logs.stdout = stdout
    logs.stderr = stderr
    execution = MagicMock()
    execution.logs = logs
    execution.text = text
    execution.error = error
    return execution


async def test_run_python_captures_stdout() -> None:
    """print() output (logs.stdout) must appear in the returned string."""
    sdk = MagicMock()
    sdk.run_code = AsyncMock(return_value=_make_execution(stdout=["hello\n", "world\n"], stderr=[]))
    result = await _E2BSandboxBackend(sdk).run_python("print('hello\\nworld')")
    assert "hello" in result
    assert "world" in result


async def test_run_python_captures_stderr() -> None:
    """stderr output (logs.stderr) must appear in the returned string."""
    sdk = MagicMock()
    sdk.run_code = AsyncMock(return_value=_make_execution(stdout=[], stderr=["warning\n"]))
    result = await _E2BSandboxBackend(sdk).run_python("import sys; print('warning', file=sys.stderr)")
    assert "warning" in result
    assert "stderr" in result


async def test_run_python_captures_expression_result() -> None:
    """execution.text (return-value display) is included alongside stdout."""
    sdk = MagicMock()
    sdk.run_code = AsyncMock(return_value=_make_execution(stdout=["line\n"], stderr=[], text="42"))
    result = await _E2BSandboxBackend(sdk).run_python("print('line'); 6*7")
    assert "line" in result
    assert "42" in result


async def test_run_python_no_output_fallback() -> None:
    """Empty execution returns the sentinel string instead of an empty string."""
    sdk = MagicMock()
    sdk.run_code = AsyncMock(return_value=_make_execution(stdout=[], stderr=[]))
    result = await _E2BSandboxBackend(sdk).run_python("x = 1")
    assert result == "(no output)"


# ---------------------------------------------------------------------------
# Handler: disabled / misconfigured state
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Seizu tool injection — sandbox inner agent gets all permitted tools
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _SubAgentModel
# ---------------------------------------------------------------------------


async def test_e2b_run_bash_streaming_passes_per_command_envs() -> None:
    """Per-command envs go to commands.run for that one command only — this is
    the primitive the remediation service's credential phase-isolation rests on."""
    chunks: list[str] = []
    sdk = MagicMock()

    async def _run(cmd: str, **kwargs: Any) -> Any:
        assert kwargs["envs"] == {"GH_TOKEN": "tok"}
        kwargs["on_stdout"]("line\n")
        return MagicMock()

    sdk.commands.run = AsyncMock(side_effect=_run)
    out = await _E2BSandboxBackend(sdk).run_bash_streaming(
        "echo line", timeout_seconds=5, on_output=chunks.append, envs={"GH_TOKEN": "tok"}
    )
    assert out == "line\n"
    assert chunks == ["line\n"]


def _patch_async_sandbox(
    created: dict[str, Any],
    *,
    connected: dict[str, Any] | None = None,
    killed: list[Any] | None = None,
    paused: list[Any] | None = None,
    connect_error: Exception | None = None,
) -> Any:
    """Patch the lazily-imported e2b AsyncSandbox and record what it was asked to do."""
    connected = {} if connected is None else connected
    killed = [] if killed is None else killed
    paused = [] if paused is None else paused

    class _FakeSandbox:
        sandbox_id = "sandbox-fake"

        async def __aenter__(self) -> "_FakeSandbox":
            return self

        async def __aexit__(self, *_a: Any) -> bool:
            return False

        async def kill(self) -> bool:
            killed.append(self)
            return True

        async def pause(self, keep_memory: bool = True) -> bool:
            paused.append({"sandbox": self, "keep_memory": keep_memory})
            return True

    async def _create(**kwargs: Any) -> "_FakeSandbox":
        created.update(kwargs)
        return _FakeSandbox()

    async def _connect(sandbox_id: str, **kwargs: Any) -> "_FakeSandbox":
        connected.update({"sandbox_id": sandbox_id, **kwargs})
        if connect_error is not None:
            raise connect_error
        resumed = _FakeSandbox()
        resumed.sandbox_id = sandbox_id
        return resumed

    module = MagicMock()
    module.AsyncSandbox.create = AsyncMock(side_effect=_create)
    module.AsyncSandbox.connect = AsyncMock(side_effect=_connect)
    return patch.dict("sys.modules", {"e2b_code_interpreter": module})


async def test_open_backend_passes_template_on_e2b_cloud() -> None:
    """On E2B cloud (no domain), the template reaches AsyncSandbox.create."""
    created: dict[str, Any] = {}
    with _patch_async_sandbox(created), patch("reporting.settings.SANDBOX_ALLOW_INTERNET", False):
        async with open_backend(api_key="k", domain="", template="claude"):
            pass
    assert created["template"] == "claude"


async def test_open_backend_ignores_template_when_self_hosted() -> None:
    """Templates are an E2B-cloud feature; a self-hosted domain must not get one,
    so the base-image install path still works on OpenKruise Agents."""
    created: dict[str, Any] = {}
    with _patch_async_sandbox(created), patch("reporting.settings.SANDBOX_ALLOW_INTERNET", False):
        async with open_backend(api_key="k", domain="sandbox.internal", template="claude"):
            pass
    assert "template" not in created
    assert created["domain"] == "sandbox.internal"


async def test_open_backend_destroys_the_sandbox_by_default() -> None:
    """The old `async with sandbox` did this; nothing may quietly stop doing it."""
    killed: list[Any] = []
    paused: list[Any] = []
    with _patch_async_sandbox({}, killed=killed, paused=paused):
        async with open_backend(api_key="k", domain=""):
            pass
    assert len(killed) == 1
    assert paused == []


async def test_open_backend_suspends_instead_of_killing_when_asked() -> None:
    """Suspension is what lets the next turn find this turn's data still there."""
    killed: list[Any] = []
    paused: list[Any] = []
    with _patch_async_sandbox({}, killed=killed, paused=paused):
        async with open_backend(api_key="k", domain="", suspend_on_exit=True):
            pass
    assert len(paused) == 1
    assert killed == []


async def test_open_backend_decides_suspension_at_exit_when_given_a_callable() -> None:
    """A turn only knows on the way out whether its sandbox is worth keeping."""
    keep = True
    killed: list[Any] = []
    paused: list[Any] = []
    with _patch_async_sandbox({}, killed=killed, paused=paused):
        async with open_backend(api_key="k", domain="", suspend_on_exit=lambda: keep):
            keep = False
    assert killed and not paused


async def test_open_backend_resumes_an_existing_sandbox() -> None:
    connected: dict[str, Any] = {}
    created: dict[str, Any] = {}
    with _patch_async_sandbox(created, connected=connected):
        async with open_backend(api_key="k", domain="", timeout_seconds=1_800, resume_sandbox_id="sbx-1") as backend:
            # Same id back: the caller compares these to decide whether files it
            # remembers writing are still there.
            assert backend.sandbox_id == "sbx-1"
    assert connected["sandbox_id"] == "sbx-1"
    assert connected["timeout"] == 1_800
    assert created == {}  # nothing new was made


async def test_a_sandbox_that_cannot_be_resumed_is_replaced_not_raised() -> None:
    """Expiry and reaping are ordinary. A fresh sandbox with a different id is
    the recovery, and the differing id is how callers learn the files are gone."""
    from e2b import SandboxNotFoundException

    created: dict[str, Any] = {}
    with _patch_async_sandbox(created, connect_error=SandboxNotFoundException("gone")):
        async with open_backend(api_key="k", domain="", resume_sandbox_id="sbx-dead") as backend:
            assert backend.sandbox_id != "sbx-dead"
    assert created  # a replacement was created


async def test_a_transient_resume_failure_is_not_treated_as_a_dead_sandbox() -> None:
    """Replacing on a timeout or rate limit leaves the old sandbox paused and
    alive while its id is overwritten by the replacement's -- alive, paid for,
    and permanently unreachable. Only "it is gone" may replace."""
    from e2b import RateLimitException

    created: dict[str, Any] = {}
    with _patch_async_sandbox(created, connect_error=RateLimitException("slow down")):
        with pytest.raises(RateLimitException):
            async with open_backend(api_key="k", domain="", resume_sandbox_id="sbx-live"):
                pass
    assert not created  # nothing was created to overwrite it with


async def test_suspending_keeps_the_memory_snapshot() -> None:
    """Filesystem-only suspension does not work, so this must not be "tidied" back.

    The code interpreter is a process. Pausing without memory brought every
    resumed sandbox back with port 49999 closed and run_python failing 502 for
    the rest of the turn -- reproduced in bare SDK code, and five ways of
    restarting the service by hand all failed. The cost of keeping memory is
    untrusted processes surviving into the next turn of one user's thread;
    see SBX-005.
    """
    paused: list[Any] = []
    with _patch_async_sandbox({}, paused=paused):
        async with open_backend(api_key="k", domain="", suspend_on_exit=True):
            pass
    assert paused and paused[0]["keep_memory"] is True


async def test_result_files_land_somewhere_that_survives_a_resume() -> None:
    """/tmp is wiped by pause/resume, so a receipt written there is a promise
    the next turn cannot keep."""
    from reporting.services.mcp_builtins.sandbox import _RESULT_DIR

    assert not _RESULT_DIR.startswith("/tmp"), "result files must outlive a suspend"
    assert _RESULT_DIR.startswith("/home/")


async def test_teardown_reports_whether_the_sandbox_was_really_suspended() -> None:
    """A pause can fail and fall back to a kill, and the caller storing the id
    has to know the difference."""
    outcomes: list[bool] = []

    class _UnpausableSandbox:
        sandbox_id = "sbx-1"
        killed = False

        async def pause(self, keep_memory: bool = True) -> bool:
            raise RuntimeError("provider refused")

        async def kill(self) -> bool:
            type(self).killed = True
            return True

    module = MagicMock()
    module.AsyncSandbox.create = AsyncMock(return_value=_UnpausableSandbox())
    with patch.dict("sys.modules", {"e2b_code_interpreter": module}):
        async with open_backend(api_key="k", domain="", suspend_on_exit=True, on_teardown=outcomes.append):
            pass

    assert outcomes == [False]
    assert _UnpausableSandbox.killed is True


# --- Episodic carry between delegations ----------------------------------------


# --- Sandbox spend metering ----------------------------------------------------


# --- Oversized results routed to the sandbox filesystem ------------------------


# --- read_file honesty ---------------------------------------------------------


# --- Sub-agent guidance --------------------------------------------------------


def test_a_receipt_previews_a_document_not_only_row_shaped_json() -> None:
    """A fetched source file is prose plus a resource object, so the row finder
    sees no list. Without a head the agent gets a bare path and cannot tell what
    it holds without spending a run_python to look."""
    from reporting.services.mcp_builtins.sandbox import _file_result_receipt

    text = "successfully downloaded text file (SHA: abc)\n\n" + ("def handler(request):\n" * 400)
    receipt = json.loads(_file_result_receipt("/home/user/seizu_results/x.json", text))

    assert receipt["status"] == "too_large_to_return"
    assert receipt["saved_to"] == "/home/user/seizu_results/x.json"
    assert "def handler(request):" in receipt["head"]
    assert receipt["lines"] > 1
    # Bounded by the preview budget, so a receipt can never be a way of pulling
    # the file back into context.
    from reporting import settings

    assert len(receipt["head"].encode()) <= settings.SANDBOX_PREVIEW_MAX_BYTES + len("\n[truncated]")


def test_a_row_shaped_receipt_profiles_columns_rather_than_sampling_rows() -> None:
    """A receipt is read to write code against the file, so it carries names,
    types and a bounded example each -- not whole rows. Two sample rows of a
    15-column vulnerability row spent most of their budget on advisory prose and
    described only the columns those two rows happened to contain."""
    from reporting.services.mcp_builtins.sandbox import _file_result_receipt

    rows = [{"repo": f"r{i}", "cve": f"CVE-{i}", "epss": 0.5} for i in range(500)]
    rows[3]["epss"] = None
    text = json.dumps([*rows])
    receipt = json.loads(_file_result_receipt("/home/user/seizu_results/y.json", text))

    assert receipt["rows"] == 500
    assert receipt["columns"]["repo"] == 'str = "r0"'
    # Nullability is unioned across the sample, not left to whichever row was
    # looked at first.
    assert receipt["columns"]["epss"] == "float|null = 0.5"
    assert "sample" not in receipt
    assert "head" not in receipt


def test_a_receipt_names_the_key_the_rows_live_under() -> None:
    """Without it the sub-agent writes `d.get("results") or d.get("rows") or []`
    and is one wrong guess from processing nothing."""
    from reporting.services.mcp_builtins.sandbox import _file_result_receipt

    text = json.dumps({"results": [{"a": 1} for _ in range(300)], "warnings": []})
    receipt = json.loads(_file_result_receipt("/home/user/seizu_results/z.json", text))

    assert receipt["rows_at"] == "results"
    assert 'json.load(open(path))["results"]' in receipt["next_step"]


def test_a_long_value_is_bounded_in_the_column_profile() -> None:
    from reporting.services.mcp_builtins.sandbox import _file_result_receipt

    text = json.dumps([{"blob": "x" * 5000} for _ in range(50)])
    receipt = json.loads(_file_result_receipt("/home/user/seizu_results/w.json", text))

    assert len(receipt["columns"]["blob"]) < 120
    assert receipt["columns"]["blob"].endswith('..."')


def test_rows_that_are_not_objects_still_get_a_sample() -> None:
    """Nothing to profile, so describing the values is the only useful shape."""
    from reporting.services.mcp_builtins.sandbox import _file_result_receipt

    text = json.dumps([f"CVE-2026-{i}" for i in range(400)])
    receipt = json.loads(_file_result_receipt("/home/user/seizu_results/v.json", text))

    assert receipt["rows"] == 400
    assert receipt["sample"] == ["CVE-2026-0", "CVE-2026-1"]


# ---------------------------------------------------------------------------
# _E2BSandboxBackend.run_bash — a non-zero exit is output, not a fault
# ---------------------------------------------------------------------------


async def test_run_bash_reports_a_non_zero_exit_instead_of_raising():
    """grep exits 1 when it matches nothing. Raising for that ended the whole
    delegation and lost every result the sub-agent had gathered (AGT-029)."""
    from e2b import CommandExitException

    sandbox = MagicMock()
    sandbox.commands.run = AsyncMock(
        side_effect=CommandExitException(stderr="no such file", stdout="partial", exit_code=2, error=None)
    )

    out = await _E2BSandboxBackend(sandbox).run_bash("grep needle missing.txt")

    assert "partial" in out
    assert "no such file" in out
    assert "exit code: 2" in out


async def test_run_bash_does_not_mention_an_exit_code_on_success():
    sandbox = MagicMock()
    sandbox.commands.run = AsyncMock(return_value=MagicMock(stdout="hello", stderr="", exit_code=0))

    out = await _E2BSandboxBackend(sandbox).run_bash("echo hello")

    assert out == "hello"


async def test_run_bash_says_something_when_a_command_fails_silently():
    from e2b import CommandExitException

    sandbox = MagicMock()
    sandbox.commands.run = AsyncMock(side_effect=CommandExitException(stderr="", stdout="", exit_code=1, error=None))

    # "(no output)" alone would read as a broken tool rather than as a verdict.
    assert await _E2BSandboxBackend(sandbox).run_bash("grep needle haystack") == "exit code: 1"


async def test_run_bash_reports_a_timeout_instead_of_raising():
    """A different exception from the exit-code one, and the first fix for this
    covered only the latter -- delegations went on dying on it (AGT-029)."""
    from e2b.exceptions import TimeoutException

    sandbox = MagicMock()
    sandbox.commands.run = AsyncMock(side_effect=TimeoutException("context deadline exceeded"))

    out = await _E2BSandboxBackend(sandbox).run_bash("grep -r needle /")

    assert "too long" in out
    assert "narrower command" in out


# ---------------------------------------------------------------------------
# The conversation's sandbox, reachable without a sub-agent (SBX-016)
# ---------------------------------------------------------------------------


def _direct_session(mocker, backend=None):
    session = MagicMock()
    session.backend = AsyncMock(return_value=backend if backend is not None else MagicMock())
    session.sandbox_id = "sbx-1"
    mocker.patch.object(sandbox_module.sandbox_session, "current_sandbox_session", return_value=session)
    return session


async def test_priming_a_file_tells_later_delegations_it_is_there(mocker):
    """The point of writing from the outer agent: a sub-agent that has not been
    delegated yet still learns the data is on disk."""
    backend = MagicMock()
    backend.write_file = AsyncMock(return_value="Wrote 12 bytes to /home/user/rows.json")
    backend.sandbox_id = "sbx-1"
    _direct_session(mocker, backend)
    ledger = sandbox_module.episodic_memory.start_session_ledger()
    try:
        out = await sandbox_module._handle_write_file(
            {"path": "/home/user/rows.json", "content": "[]", "purpose": "the CVE rows"}, None
        )
    finally:
        sandbox_module.episodic_memory.clear_session_ledger()

    assert out["path"] == "/home/user/rows.json"
    assert [(r.path, r.purpose) for r in ledger.receipts] == [("/home/user/rows.json", "the CVE rows")]


async def test_a_direct_sandbox_call_without_a_conversation_says_so(mocker):
    mocker.patch.object(sandbox_module.sandbox_session, "current_sandbox_session", return_value=None)

    for handler, args in (
        (sandbox_module._handle_write_file, {"path": "/home/user/a", "content": "x"}),
        (sandbox_module._handle_read_file, {"path": "/home/user/a"}),
        (sandbox_module._handle_list_files, {}),
        (sandbox_module._handle_run_python, {"code": "print(1)"}),
    ):
        out = await handler(args, None)
        assert "only available inside a chat conversation" in out["error"]


async def test_a_sandbox_that_will_not_open_is_reported_not_raised(mocker):
    session = MagicMock()
    session.backend = AsyncMock(side_effect=RuntimeError("no sandbox to attach to"))
    mocker.patch.object(sandbox_module.sandbox_session, "current_sandbox_session", return_value=session)

    out = await sandbox_module._handle_read_file({"path": "/home/user/a"}, None)

    # A step that attaches rather than owns cannot open one (SBX-015).
    assert "Could not open" in out["error"] and "RuntimeError" in out["error"]


async def test_direct_sandbox_output_is_bounded(mocker):
    backend = MagicMock()
    backend.read_file = AsyncMock(return_value="x" * 200_000)
    _direct_session(mocker, backend)
    mocker.patch("reporting.settings.SANDBOX_MAX_OUTPUT_BYTES", 1_000)

    out = await sandbox_module._handle_read_file({"path": "/home/user/big"}, None)

    # Bounded to the same setting the sub-agent's own reads are, marker included.
    assert len(out["result"].encode()) < 1_100
    assert "truncated" in out["result"]


async def test_the_sandbox_tools_share_one_permission_and_need_no_approval():
    """Code in the sandbox reaches nothing of Seizu's (SBX-009, SBX-016)."""
    direct = sandbox_module._direct_tools()
    assert {t.name for t in direct} == {
        "sandbox__write_file",
        "sandbox__read_file",
        "sandbox__list_files",
        "sandbox__run_python",
        "sandbox__run_script",
        "sandbox__run_bash",
    }
    for tool in direct:
        assert tool.required_permissions == [Permission.SANDBOX_DELEGATE.value]
        # chat_only: the sandbox is a conversation's, so it has no meaning on the
        # MCP server endpoint.
        assert tool.chat_only is True
        assert tool.chat_safe_without_confirmation is True


async def test_plugin_skill_materializes_immutable_files_and_marker_last(mocker):
    from reporting.schema.plugins import PluginFile, PluginFileInfo, PluginSkillItem

    skill = PluginSkillItem(
        plugin_id="security",
        skill_id="review",
        portable_name="review",
        title="Review",
        description="Review things",
        template="Review.",
        source_path="skills/review",
        revision=2,
        package_digest="abc123" * 10,
        has_scripts=True,
    )
    backend = MagicMock()
    backend.read_file = AsyncMock(side_effect=[FileNotFoundError(), skill.package_digest])
    backend.run_python = AsyncMock(return_value="SEIZU_PLUGIN_FILES_WRITTEN")
    backend.write_file = AsyncMock(return_value="ok")
    _direct_session(mocker, backend)
    mocker.patch.object(
        sandbox_module.report_store,
        "list_plugin_files",
        new=AsyncMock(
            return_value=[
                PluginFileInfo(
                    path="skills/review/scripts/check.sh",
                    media_type="text/x-shellscript",
                    size=10,
                    sha256="a" * 64,
                    etag='"a"',
                )
            ]
        ),
    )
    mocker.patch.object(
        sandbox_module.report_store,
        "read_plugin_file",
        new=AsyncMock(
            return_value=PluginFile(
                path="skills/review/scripts/check.sh",
                content=b"#!/bin/sh\n",
            )
        ),
    )

    root = await sandbox_module.materialize_plugin_skill(skill)

    assert root == "/home/user/seizu_plugins/security/2-abc123abc123/skills/review"
    # One program writes the whole tree, so a package of large assets does not
    # build a program per file (SBX-017).
    assert backend.run_python.await_count == 1
    assert "check.sh" in backend.run_python.await_args.args[0]
    assert backend.write_file.await_args.args[0].endswith("/.seizu-package-digest")
    assert backend.write_file.await_args.args[1] == skill.package_digest


async def test_materializing_a_scripted_skill_opens_the_sandbox_if_needed(mocker):
    """SBX-018: its instructions address the materialized path, so it must exist.

    Refusing to open here left `verify_packaged_assets` reading a path that was
    never written -- the sandbox opens later in the turn, after the render.
    """
    from reporting.schema.plugins import PluginFile, PluginFileInfo, PluginSkillItem

    skill = PluginSkillItem(
        plugin_id="security",
        skill_id="review",
        portable_name="review",
        title="Review",
        description="Review things",
        template="Review.",
        source_path="skills/review",
        revision=2,
        package_digest="abc123" * 10,
        has_scripts=True,
    )
    backend = MagicMock()
    backend.read_file = AsyncMock(side_effect=[FileNotFoundError(), skill.package_digest])
    backend.run_python = AsyncMock(return_value="SEIZU_PLUGIN_FILES_WRITTEN")
    backend.write_file = AsyncMock(return_value="ok")
    session = MagicMock()
    session.opened = False
    session.backend = AsyncMock(return_value=backend)
    mocker.patch.object(sandbox_module.sandbox_session, "current_sandbox_session", return_value=session)
    mocker.patch.object(
        sandbox_module.report_store,
        "list_plugin_files",
        new=AsyncMock(
            return_value=[
                PluginFileInfo(
                    path="skills/review/scripts/check.sh",
                    media_type="text/x-shellscript",
                    size=10,
                    sha256="a" * 64,
                    etag='"a"',
                )
            ]
        ),
    )
    mocker.patch.object(
        sandbox_module.report_store,
        "read_plugin_file",
        new=AsyncMock(return_value=PluginFile(path="skills/review/scripts/check.sh", content=b"#!/bin/sh\n")),
    )

    root = await sandbox_module.materialize_plugin_skill(skill)

    assert root == "/home/user/seizu_plugins/security/2-abc123abc123/skills/review"
    session.backend.assert_awaited()


async def test_materialization_outside_a_conversation_is_a_no_op(mocker):
    from reporting.schema.plugins import PluginSkillItem

    skill = PluginSkillItem(
        plugin_id="security",
        skill_id="review",
        portable_name="review",
        title="Review",
        description="Review things",
        template="Review.",
        source_path="skills/review",
        revision=2,
        package_digest="abc123" * 10,
        has_scripts=True,
    )
    mocker.patch.object(sandbox_module.sandbox_session, "current_sandbox_session", return_value=None)

    assert await sandbox_module.materialize_plugin_skill(skill) is None


async def test_a_script_without_its_executable_bit_runs_through_its_shebang(mocker, tmp_path):
    """An object-store workspace (bedrock, s3 storage) may not keep the mode a
    materialized script was written with; the program still runs it."""
    import subprocess
    import sys

    from reporting.schema.plugins import PluginFile, PluginSkillItem

    skill = PluginSkillItem(
        plugin_id="security",
        skill_id="review",
        portable_name="review",
        title="Review",
        description="Review things",
        template="Review.",
        source_path="skills/review",
        revision=2,
        package_digest="abc123" * 10,
        has_scripts=True,
    )
    root = tmp_path / "skill"
    (root / "scripts").mkdir(parents=True)
    script = root / "scripts" / "check.sh"
    script.write_text('#!/bin/sh\necho "ran with $1"\n')
    script.chmod(0o644)

    def _run_in_tmp(code: str) -> str:
        # The program the sandbox would run, pointed at this directory.
        program = code.replace("/home/user/seizu_plugins/security/2-abc123abc123/skills/review", str(root))
        return subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=True).stdout

    backend = MagicMock()
    backend.run_python = AsyncMock(side_effect=_run_in_tmp)
    mocker.patch.object(sandbox_module.report_store, "get_enabled_plugin_skill", new=AsyncMock(return_value=skill))
    mocker.patch.object(
        sandbox_module.report_store,
        "read_plugin_file",
        new=AsyncMock(return_value=PluginFile(path="skills/review/scripts/check.sh", content=b"#!/bin/sh\n")),
    )
    mocker.patch.object(sandbox_module, "_direct_backend", new=AsyncMock(return_value=(backend, "")))
    mocker.patch.object(
        sandbox_module,
        "materialize_plugin_skill",
        new=AsyncMock(return_value="/home/user/seizu_plugins/security/2-abc123abc123/skills/review"),
    )

    result = await sandbox_module._handle_run_script(
        {"plugin_id": "security", "skill_id": "review", "script": "check.sh", "arguments": ["x"]}, None
    )

    assert result["returncode"] == 0, result
    assert result["stdout"] == "ran with x\n"


# ---------------------------------------------------------------------------
# Results too large for the conversation
# ---------------------------------------------------------------------------


@pytest.fixture
def saved(mocker) -> Any:
    """A conversation sandbox whose written files are kept in a dict."""
    files: dict[str, str] = {}

    async def _write(path: str, content: str) -> str:
        files[path] = content
        return "ok"

    backend = _make_fake_backend()
    backend.write_file = AsyncMock(side_effect=_write)
    _direct_session(mocker, backend)
    mocker.patch("reporting.settings.SANDBOX_ENABLED", True)
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_ROWS", 200)
    mocker.patch("reporting.settings.SANDBOX_MAX_OUTPUT_BYTES", 50_000)
    mocker.patch("reporting.settings.SANDBOX_INLINE_RESULT_BUDGET_TOKENS", 0)
    sandbox_module.begin_agent_scope(purpose="count the CVEs")
    return SimpleNamespace(files=files, backend=backend)


def _rows(count: int) -> str:
    return json.dumps({"results": [{"id": f"CVE-{index}", "severity": "high"} for index in range(count)]})


async def test_a_result_that_fits_is_returned_unchanged(saved) -> None:
    text = _rows(10)
    assert await sandbox_module.fit_tool_result(_current_user(), "graph__query", text) == text
    assert saved.files == {}


@pytest.mark.parametrize("text", [_rows(500), "x" * 60_000], ids=["rows", "bytes"])
async def test_an_oversized_result_is_saved_whole_and_described(saved, text: str) -> None:
    ledger = sandbox_module.episodic_memory.start_session_ledger()
    try:
        out = json.loads(await sandbox_module.fit_tool_result(_current_user(), "graph__query", text))
    finally:
        sandbox_module.episodic_memory.clear_session_ledger()

    assert out["status"] == "too_large_to_return"
    assert saved.files == {out["saved_to"]: text}
    # Later turns are told what the file is and why it was fetched.
    manifest = ledger.render_receipts("sandbox-test", 4_000)
    assert out["saved_to"] in manifest
    assert "count the CVEs" in manifest


@pytest.mark.parametrize(
    "value",
    [
        ["x" * 180_000, "y" * 180_000],
        [["x" * 180_000], ["y"]],
        [{f"column_{index}": "v" * 80 for index in range(5_000)}],
        {f"key_{index}": "漢" * 80 for index in range(5_000)},
        {"results": [1] * 500, "truncated": True, "truncated_reasons": "r" * 90_000},
        "漢" * 60_000,
    ],
    ids=["long-strings", "long-lists", "many-columns", "many-keys", "long-marker", "text"],
)
@pytest.mark.parametrize("limit", [50_000, 2_000, 300])
async def test_a_receipt_is_never_over_the_limit(saved, mocker, value: Any, limit: int) -> None:
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", limit)
    text = value if isinstance(value, str) else json.dumps(value)
    out = await sandbox_module.fit_tool_result(_current_user(), "graph__query", text)
    assert len(out.encode()) <= limit
    assert saved.files == {json.loads(out)["saved_to"]: text}


async def test_a_receipt_counts_the_columns_it_leaves_out(mocker) -> None:
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", 5_000)
    text = json.dumps([{f"column_{index}": "v" * 80 for index in range(500)}])
    receipt = json.loads(sandbox_module._file_result_receipt("/f.json", text))
    assert receipt["columns"] and "column_0" in receipt["columns"]
    assert len(receipt["columns"]) + receipt["columns_not_shown"] == 500


async def test_a_lower_chat_limit_holds_for_results_shown_inline(saved, mocker) -> None:
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", 1_000)
    small, large = "x" * 1_000, "x" * 1_500
    assert await sandbox_module.fit_tool_result(_current_user(), "graph__query", small) == small
    out = json.loads(await sandbox_module.fit_tool_result(_current_user(), "graph__query", large))
    assert saved.files == {out["saved_to"]: large}
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", 0)
    assert await sandbox_module.fit_tool_result(_current_user(), "graph__query", large) == large


@pytest.mark.parametrize(
    ("text", "suffix", "reader"),
    [
        ("line one\n" * 9_000, ".txt", "open(path).read()"),
        (json.dumps({"a": "x" * 60_000}), ".json", "json.load(open(path))"),
    ],
    ids=["text", "json"],
)
async def test_a_receipt_names_a_reader_that_works(saved, tmp_path, text: str, suffix: str, reader: str) -> None:
    out = json.loads(await sandbox_module.fit_tool_result(_current_user(), "ext__docs__read", text))
    assert out["saved_to"].endswith(suffix)
    assert f"({reader} gives" in out["next_step"]
    path = tmp_path / "result"
    path.write_text(text)
    with contextlib.ExitStack() as files:
        read = eval(reader, {"json": json, "open": lambda name: files.enter_context(open(name)), "path": path})
    assert read == (text if suffix == ".txt" else json.loads(text))


async def test_results_are_saved_once_an_agent_has_been_shown_enough(saved, mocker) -> None:
    mocker.patch("reporting.settings.SANDBOX_INLINE_RESULT_BUDGET_TOKENS", 4_000)
    text = _rows(150)
    results = [await sandbox_module.fit_tool_result(_current_user(), "graph__query", text) for _ in range(6)]
    assert results[0] == text
    assert "too_large_to_return" in results[-1]
    # Another agent has an allowance of its own.
    sandbox_module.begin_agent_scope("other")
    assert await sandbox_module.fit_tool_result(_current_user(), "graph__query", text) == text


async def test_a_result_that_cannot_be_saved_is_cut_not_lost(saved) -> None:
    saved.backend.write_file = AsyncMock(side_effect=RuntimeError("down"))
    out = await sandbox_module.fit_tool_result(_current_user(), "graph__query", "x" * 60_000)
    assert out.endswith("[truncated]")
    assert len(out) == 50_000


@pytest.mark.parametrize("text", [_rows(500), json.dumps([{"id": index} for index in range(500)])])
@pytest.mark.parametrize("limit", [50_000, 4_096])
async def test_a_result_that_cannot_be_saved_keeps_both_limits(saved, mocker, text: str, limit: int) -> None:
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", limit)
    saved.backend.write_file = AsyncMock(side_effect=RuntimeError("down"))
    out = await sandbox_module.fit_tool_result(_current_user(), "graph__query", text)
    assert len(out.encode()) <= limit
    cut = json.loads(out)
    assert 0 < len(cut["results"]) <= 200
    assert cut["truncated"] is True and cut["total_rows"] == 500


async def test_nothing_is_saved_when_chat_has_no_sandbox_tools(saved, mocker) -> None:
    mocker.patch("reporting.settings.MCP_ENABLED_BUILTINS", ["graph"])
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", 1_000)
    assert sandbox_module.result_fetch_limits(_current_user()) == (200, 1_000)
    assert await sandbox_module.fit_tool_result(_current_user(), "graph__query", _rows(500)) == _rows(500)
    assert saved.files == {}


async def test_a_receipt_says_when_an_external_result_was_cut() -> None:
    text = "line\n" * 20_000 + TEXT_TRUNCATION_MARKER
    receipt = json.loads(sandbox_module._file_result_receipt("/f.txt", text))
    assert receipt["truncated"] is True and receipt["truncated_reasons"] == ["byte_limit"]
    assert "holds only part of the result" in receipt["next_step"]


async def test_without_the_sandbox_permission_nothing_is_fetched_or_saved_beyond_the_chat_limits(saved, mocker) -> None:
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", 1_000)
    allowed = _current_user()
    plain = CurrentUser(user=allowed.user, jwt_claims={}, permissions=frozenset({Permission.CHAT_USE.value}))
    assert sandbox_module.result_fetch_limits(plain) == (200, 1_000)
    assert sandbox_module.result_fetch_limits(allowed)[0] > 200
    text = _rows(500)
    assert await sandbox_module.fit_tool_result(plain, "graph__query", text) == text
    assert saved.files == {}


async def test_long_command_output_keeps_both_ends_and_saves_the_rest(saved, mocker) -> None:
    mocker.patch("reporting.settings.SANDBOX_MAX_OUTPUT_BYTES", 1_000)
    printed = "START" + "x" * 5_000 + "END"
    saved.backend.run_bash = AsyncMock(return_value=printed)
    out = await sandbox_module._handle_run_bash({"command": "make"}, None)
    assert out["result"].startswith("START")
    assert out["result"].endswith("END")
    assert saved.files[out["saved_to"]] == printed


@pytest.mark.parametrize("printed", ["x" * 1_500, "x" * 60_000, "漢" * 2_000, "\n" * 3_000])
async def test_command_output_fits_a_lower_chat_limit(saved, mocker, printed: str) -> None:
    """Chat replaces a larger response with an error, losing the output and its path."""
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", 1_000)
    saved.backend.run_bash = AsyncMock(return_value=printed)
    out = await sandbox_module._handle_run_bash({"command": "make"}, None)
    assert json_size_bytes(out, indent=2) <= 1_000
    assert out["result"] and saved.files[out["saved_to"]] == printed


async def test_a_file_read_fits_a_lower_chat_limit(saved, mocker) -> None:
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", 1_000)
    saved.backend.read_file = AsyncMock(return_value="x" * 1_500)
    out = await sandbox_module._handle_read_file({"path": "/f"}, None)
    assert json_size_bytes(out, indent=2) <= 1_000
    assert out["truncated"] is True and "1500-byte file" in out["note"]


async def test_long_script_output_is_saved(saved, mocker) -> None:
    skill = SimpleNamespace(has_scripts=True, revision=1, source_path="skills/review")
    mocker.patch.object(sandbox_module.report_store, "get_enabled_plugin_skill", new=AsyncMock(return_value=skill))
    mocker.patch.object(sandbox_module.report_store, "read_plugin_file", new=AsyncMock(return_value=object()))
    mocker.patch.object(sandbox_module, "materialize_plugin_skill", new=AsyncMock(return_value="/root"))
    mocker.patch("reporting.settings.CHAT_TOOL_RESULT_MAX_BYTES", 1_000)
    printed = {"returncode": 3, "stdout": "x" * 1_500, "stderr": "bad"}
    saved.backend.run_python = AsyncMock(return_value=json.dumps(printed))
    out = await sandbox_module._handle_run_script({"plugin_id": "p", "skill_id": "s", "script": "a.sh"}, None)
    assert json_size_bytes(out, indent=2) <= 1_000
    assert out["returncode"] == 3
    assert saved.files[out["saved_to"]] == "x" * 1_500 + "bad"


async def test_a_command_is_required(saved) -> None:
    assert "error" in await sandbox_module._handle_run_bash({"command": " "}, None)
    saved.backend.run_bash.assert_not_awaited()


# ---------------------------------------------------------------------------
# Agents sharing one interpreter
# ---------------------------------------------------------------------------


def _interpreter() -> Any:
    namespace: dict[str, Any] = {"__name__": "__main__"}

    async def _run(code: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(compile(code, "<interpreter>", "exec"), namespace)
        return out.getvalue()

    return _run


async def test_agents_keep_their_own_python_variables(saved) -> None:
    """Run for real: the wrapper is code, so a mock would prove nothing."""
    saved.backend.run_python = AsyncMock(side_effect=_interpreter())

    async def _python(key: str, code: str) -> str:
        sandbox_module.begin_agent_scope(key)
        return (await sandbox_module._handle_run_python({"code": code}, None))["result"]

    await _python("a", "import math\nrows = [1, 2, 3]\ndef total():\n    return sum(rows)")
    await _python("b", "rows = 'other'")
    # Persisted for the agent that set them, functions and imports included.
    assert await _python("a", "print(math.floor(2.5))\ntotal()") == "2\n6\n"
    assert await _python("b", "rows") == "'other'\n"
    assert (await sandbox_module._handle_run_python({"code": "'rows' in globals()"}, None))["result"] == "True\n"
    sandbox_module.begin_agent_scope("c")
    assert (await sandbox_module._handle_run_python({"code": "'rows' in globals()"}, None))["result"] == "False\n"


async def test_a_finished_agents_variables_are_freed(saved) -> None:
    interpreter = _interpreter()
    saved.backend.run_python = AsyncMock(side_effect=interpreter)
    for key in ("a", "b"):
        sandbox_module.begin_agent_scope(key)
        await sandbox_module._handle_run_python({"code": f"mine = '{key}'"}, None)
    await sandbox_module.release_agent_scope()

    assert "'b'" not in await interpreter("import builtins\nprint(list(builtins._seizu_agents))")
    sandbox_module.begin_agent_scope("a")
    assert (await sandbox_module._handle_run_python({"code": "mine"}, None))["result"] == "'a'\n"


async def test_freeing_variables_leaves_the_main_agents_alone(saved) -> None:
    interpreter = _interpreter()
    saved.backend.run_python = AsyncMock(side_effect=interpreter)
    await interpreter("gc = {'total': 3}\nbuiltins = 'mine'")
    sandbox_module.begin_agent_scope("a")
    await sandbox_module._handle_run_python({"code": "x = 1"}, None)
    await sandbox_module.release_agent_scope()
    assert await interpreter("print(gc['total'], builtins)") == "3 mine\n"


async def test_nothing_is_freed_for_an_agent_that_ran_no_python(saved) -> None:
    sandbox_module.begin_agent_scope("a")
    await sandbox_module.release_agent_scope()
    saved.backend.run_python.assert_not_awaited()


async def test_failing_to_free_variables_is_not_an_error(saved) -> None:
    sandbox_module.begin_agent_scope("a")
    await sandbox_module._handle_run_python({"code": "x = 1"}, None)
    saved.backend.run_python = AsyncMock(side_effect=RuntimeError("gone"))
    await sandbox_module.release_agent_scope()
    saved.backend.run_python.assert_awaited_once()


async def test_a_receipt_says_when_the_saved_result_was_cut() -> None:
    rows = [{"id": index} for index in range(5)]
    whole = json.loads(sandbox_module._file_result_receipt("/f.json", json.dumps({"results": rows})))
    cut = json.loads(
        sandbox_module._file_result_receipt(
            "/f.json",
            json.dumps(
                {"results": rows, "truncated": True, "truncated_reasons": ["row_limit"], "total_rows_at_least": 6}
            ),
        )
    )
    assert "truncated" not in whole and "The full result is in /f.json" in whole["next_step"]
    assert cut["truncated"] is True and cut["total_rows_at_least"] == 6
    assert "full result" not in cut["next_step"] and "only part of the result" in cut["next_step"]
    assert 'json.load(open(path))["results"]' in cut["next_step"]


async def test_an_outline_of_many_strings_stays_small(mocker) -> None:
    mocker.patch("reporting.settings.SANDBOX_PREVIEW_MAX_BYTES", 2_000)
    text = json.dumps({f"{index}{chr(0x6F22) * 300}": chr(0x6F22) * 600 for index in range(40)})
    receipt = sandbox_module._file_result_receipt("/f.json", text)
    assert len(json.loads(receipt)["keys"]) == 40
    assert len(receipt) < 50_000


async def test_long_keys_that_start_alike_are_kept_apart() -> None:
    outline = sandbox_module._object_outline(json.dumps({"x" * 61 + "a": 1, "x" * 61 + "b": 2, "short": 3}), 2_000)
    assert outline is not None and len(outline) == 3
    assert outline["short"] == "int = 3"
    assert sum("cut from 62 characters" in key for key in outline) == 2


async def test_the_main_agent_uses_the_interpreter_as_it_is(saved) -> None:
    sandbox_module.begin_agent_scope()
    await sandbox_module._handle_run_python({"code": "x = 1"}, None)
    saved.backend.run_python.assert_awaited_once_with("x = 1")


async def test_a_saved_object_is_outlined_key_by_key(saved, mocker) -> None:
    """A note at the end of a large object is seen, and lists say how long they are."""
    mocker.patch("reporting.settings.SANDBOX_PREVIEW_MAX_BYTES", 400)
    schema = {
        "labels": [f"Label{index}" for index in range(9_000)],
        "dialect": "Property names per label come from CALL meta.nodetypeproperties().",
        "nested": {"a": 1, "b": 2},
    }
    out = json.loads(await sandbox_module.fit_tool_result(_current_user(), "graph__schema", json.dumps(schema)))
    assert schema["dialect"] in out["keys"]["dialect"]
    assert out["keys"]["labels"].startswith('list of 9000, starting ["Label0", "Label1"')
    assert out["keys"]["nested"] == "object with 2 keys"
    assert len(json.dumps(out)) < 1_500
