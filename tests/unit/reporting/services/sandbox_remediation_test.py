"""Tests for the phase-isolated sandbox remediation service."""

import logging
import os
from contextlib import ExitStack, asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reporting import settings
from reporting.services import sandbox_agent, sandbox_remediation
from reporting.services.sandbox_remediation import (
    RemediationRunResult,
    config_error,
    run_ci_fix,
    run_conflict_fix,
    run_remediation,
    validate_target,
)

_GH_TOKEN = "ghp_supersecret123"
_AGENT_KEY = "sk-ant-agentkey456"

_TARGET: dict[str, Any] = {
    "repo": "org/app",
    "base_branch": "main",
    "branch_name": "seizu/dependency-update/pip-requests",
    "prompt": "Update requests to 2.32.4",
    "pr_title": "Bump requests",
    "pr_body_fallback": "Bumps `requests` to a newer version.",
}


class _FakeBackend:
    """Records every phase command with the envs it received."""

    def __init__(self, outputs: dict[str, str] | None = None, fail_phase: str | None = None) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.files: dict[str, str] = {}
        self._outputs = outputs or {}
        self._fail_phase = fail_phase

    async def write_file(self, path: str, content: str) -> str:
        self.files[path] = content
        return f"Wrote {path}"

    async def read_file(self, path: str) -> str:
        # Handoff files the agent sandbox reads for the push sandbox.
        defaults = {
            sandbox_remediation.CHANGES_B64_PATH: "cGF0Y2g=",  # base64("patch")
            sandbox_remediation.PR_TITLE_PATH: "Bump requests",
            sandbox_remediation.PR_BODY_PATH: "Bumps requests.",
        }
        return self.files.get(path, defaults.get(path, ""))

    async def get_host(self, port: int) -> str:
        return f"{port}-fakesandbox.e2b.app"

    async def get_traffic_access_token(self) -> str:
        return "e2b-traffic-tok"

    async def run_bash_streaming(
        self, cmd: str, *, timeout_seconds: int, on_output: Any, envs: dict[str, str] | None = None
    ) -> str:
        # Every phase runs in a subshell, so its exit never reaches the login shell.
        assert cmd.startswith("(\n") and cmd.endswith("\n)"), cmd[:80]
        phase = _phase_of(cmd)
        self.calls.append((phase, dict(envs or {})))
        output = self._outputs.get(phase, f"{phase} ok\n")
        on_output(output)
        if self._fail_phase == phase:
            raise RuntimeError(f"command exited with code 1 in {phase}")
        return output


def _phase_of(cmd: str) -> str:
    # Order matters: both the setup and push scripts clone, so match the more
    # specific markers (agent CLI, gh pr create) before the generic clone check.
    if "litellm --config" in cmd:
        return "proxy_start"
    if "npm install -g" in cmd:
        return "install"  # agent-sandbox install (gh + provider CLI)
    if "gh pr list --head" in cmd:
        return "guard"
    if "claude -p" in cmd or "codex exec" in cmd or "opencode run" in cmd:
        return "agent"
    if "git diff --binary" in cmd:
        return "extract"  # create- and fix-mode extract both emit a binary diff
    if "gh pr create" in cmd:
        return "push"  # push-sandbox script (clone + apply + commit + push + PR)
    if "gh pr view" in cmd and "git push origin" in cmd:
        return "push"  # fix-mode push (existing PR: fast-forward push, no create)
    if "--force-with-lease" in cmd:
        return "push"  # conflict-mode push (replaces the existing PR branch)
    if "git clone" in cmd or "git checkout -b" in cmd:
        return "setup"  # agent-sandbox clone + branch (no PR)
    if "cli/cli/releases" in cmd:
        return "push_install"  # push-sandbox install (gh only, no npm/git)
    return "unknown"


def _patched_backend(backend: _FakeBackend, captured: dict[str, Any] | None = None) -> Any:
    """Yield the SAME backend for every open_backend() call (both sandboxes),
    accumulating all phases on one .calls list — for tests that only inspect the
    agent sandbox. ``captured`` records the LAST open's kwargs."""

    @asynccontextmanager
    async def _ctx(**kwargs: Any):  # type: ignore[misc]
        if captured is not None:
            captured.update(kwargs)
        yield backend

    return _patch_open_backend(_ctx)


def _patched_open(backends: list[_FakeBackend], opens: list[dict[str, Any]]) -> Any:
    """Yield a distinct backend per open_backend() call and record each open's
    kwargs — for tests that assert the sandbox split (proxy/agent/push)."""
    state = {"n": 0}

    @asynccontextmanager
    async def _ctx(**kwargs: Any):  # type: ignore[misc]
        opens.append(kwargs)
        idx = state["n"]
        state["n"] += 1
        yield backends[idx] if idx < len(backends) else _FakeBackend()

    return _patch_open_backend(_ctx)


def _patch_open_backend(ctx: Any) -> ExitStack:
    """Patch open_backend in BOTH namespaces that call it (the agent/push
    sandboxes via sandbox_remediation, the credential proxy via sandbox_agent)
    with one shared context factory, so opens stay in a single ordered sequence."""
    stack = ExitStack()
    stack.enter_context(patch("reporting.services.sandbox_remediation.open_backend", new=ctx))
    stack.enter_context(patch("reporting.services.sandbox_agent.open_backend", new=ctx))
    return stack


def _settings(**overrides: Any) -> ExitStack:
    values: dict[str, Any] = {
        "SANDBOX_AGENT_PROVIDER": "claude",
        "SANDBOX_AGENT_API_KEY": _AGENT_KEY,
        "SANDBOX_AGENT_API_KEY_COMMAND": "",
        "SANDBOX_AGENT_BASE_URL": "",
        "SANDBOX_AGENT_MODEL": "",
        "REMEDIATION_TIMEOUT_SECONDS": 100,
        "REMEDIATION_GH_VERSION": "2.62.0",
        "REMEDIATION_GH_SHA256": "",
        "SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED": False,
        "SANDBOX_AGENT_CREDENTIAL_PROXY_MAX_BUDGET": "5",
        "SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE": "seizu-litellm-proxy:build-1",
        "SANDBOX_AGENT_E2B_TEMPLATE": "seizu-agent:build-1",
        "REMEDIATION_GITHUB_HOST": "github.com",
        "REMEDIATION_GITHUB_TOKEN": _GH_TOKEN,
        "REMEDIATION_USE_FORK": False,
        "REMEDIATION_FORK_ORG": "",
        "REMEDIATION_GIT_USER": "bot",
        "REMEDIATION_GIT_EMAIL": "bot@localhost",
        "SANDBOX_API_KEY": "e2b-key",
        "SANDBOX_DOMAIN": "",
        "SANDBOX_MAX_OUTPUT_BYTES": 50_000,
        "SANDBOX_PROVIDER": "e2b",
        "SANDBOX_AGENT_SANDBOX_PROVIDER": "",
        "SANDBOX_AGENT_MODEL_PROVIDER": "",
    }
    values.update(overrides)
    stack = ExitStack()
    # Removed settings are read from the environment, which a developer's .env
    # may still carry.
    stack.enter_context(patch.dict(os.environ))
    for name in settings._REMOVED_SANDBOX_AGENT_SETTINGS:
        os.environ.pop(name, None)
    for name, value in values.items():
        stack.enter_context(patch(f"reporting.settings.{name}", value))
    return stack


# ---------------------------------------------------------------------------
# Credential phase isolation — the core security property
# ---------------------------------------------------------------------------


async def test_two_sandboxes_isolate_the_token_from_the_agent() -> None:
    # THE core property: the untrusted agent runs in one sandbox (never with the
    # GitHub token); the push runs in a SEPARATE fresh sandbox that never ran the
    # agent — so a persistence attack planted during the agent phase can't reach
    # the token.
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    opens: list[dict[str, Any]] = []
    with _settings(), _patched_open([agent, push], opens):
        result = await run_remediation(**_TARGET)

    # Two distinct sandboxes.
    assert len(opens) == 2
    assert [p for p, _ in agent.calls] == ["install", "setup", "guard", "agent", "extract"]
    assert [p for p, _ in push.calls] == ["push_install", "push"]

    envs = dict(agent.calls)
    # Install runs with no secrets (only the non-secret pinned gh version); the
    # setup/guard phases have the token (pre-agent, trusted).
    assert envs["install"] == {"SEIZU_GH_VERSION": "2.62.0"}
    assert envs["setup"]["GH_TOKEN"] == _GH_TOKEN
    assert envs["guard"]["GH_TOKEN"] == _GH_TOKEN
    # THE invariant — the agent never sees the GitHub token, and neither does
    # the extract phase that runs after it in the same (now-tainted) sandbox.
    assert envs["agent"] == {"ANTHROPIC_API_KEY": _AGENT_KEY}
    assert "GH_TOKEN" not in envs["agent"]
    assert "GH_TOKEN" not in envs["extract"]

    # The push sandbox holds the token, but it never ran the agent.
    push_env = dict(push.calls)["push"]
    assert push_env["GH_TOKEN"] == _GH_TOKEN
    assert push_env["GH_ENTERPRISE_TOKEN"] == _GH_TOKEN
    assert push_env["SEIZU_PR_TITLE"] == _TARGET["pr_title"]
    assert "ANTHROPIC_API_KEY" not in push_env

    # No secrets at creation for either sandbox. Both come from the agent
    # template (git, gh and the CLIs, pinned): the push sandbox is fresh, not a
    # different image.
    assert all("envs" not in o for o in opens)
    assert opens[0]["template"] == "seizu-agent:build-1"
    assert opens[0]["allow_internet"] is True
    assert opens[1]["template"] == "seizu-agent:build-1"

    assert result.status == "completed"
    assert result.pr_url == "https://github.com/org/app/pull/42"


# ---------------------------------------------------------------------------
# On Bedrock AgentCore (SBX-022)
# ---------------------------------------------------------------------------

_BEDROCK: dict[str, Any] = {
    "SANDBOX_PROVIDER": "bedrock",
    "SANDBOX_BEDROCK_REGION": "us-west-2",
    "SANDBOX_BEDROCK_RUNTIME_ARN": "",
    "SANDBOX_BEDROCK_RUNTIME_NAME": "",
    "SANDBOX_AGENT_BEDROCK_IMAGE": "123456789012.dkr.ecr.us-west-2.amazonaws.com/seizu-agent:1",
    "SANDBOX_AGENT_BEDROCK_ROLE_ARN": "arn:aws:iam::123456789012:role/seizu-agent",
    "SANDBOX_AGENT_BEDROCK_SUBNETS": [],
    "SANDBOX_AGENT_BEDROCK_SECURITY_GROUPS": [],
    "SANDBOX_AGENT_BEDROCK_RUNTIME_NAME": "",
    "SANDBOX_AGENT_BEDROCK_RUNTIME_ARN": "",
    "SANDBOX_AGENT_BEDROCK_MANAGE_RUNTIME": True,
}


async def test_on_bedrock_both_sandboxes_open_on_the_agent_runtime() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    opens: list[dict[str, Any]] = []
    with _settings(**_BEDROCK), _patched_open([agent, push], opens):
        result = await run_remediation(**_TARGET)

    assert result.status == "completed", result.error
    # Still two sandboxes -- the push one a fresh session that never ran the agent.
    assert len(opens) == 2
    assert all(o["sandbox_provider"] == "bedrock" and o["bedrock_runtime"] == "agent" for o in opens)
    assert all(o["allow_internet"] is True for o in opens)
    envs = dict(agent.calls)
    assert "GH_TOKEN" not in envs["agent"] and "GH_TOKEN" not in envs["extract"]
    assert dict(push.calls)["push"]["GH_TOKEN"] == _GH_TOKEN


async def test_remediation_can_run_on_e2b_while_chat_runs_on_bedrock() -> None:
    opens: list[dict[str, Any]] = []
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    with (
        _settings(**{**_BEDROCK, "SANDBOX_AGENT_SANDBOX_PROVIDER": "e2b"}),
        _patched_open([_FakeBackend(), push], opens),
    ):
        result = await run_remediation(**_TARGET)
    assert result.status == "completed", result.error
    assert [o["sandbox_provider"] for o in opens] == ["e2b", "e2b"]


async def test_bedrock_models_with_the_runtime_role_carry_no_key(caplog: pytest.LogCaptureFixture) -> None:
    """No key anywhere: the agent uses its sandbox's role, and nothing long-lived is exposed."""
    sandbox_agent._warned_static_key = False
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    with (
        _settings(
            **_BEDROCK, SANDBOX_AGENT_MODEL_PROVIDER="bedrock", SANDBOX_AGENT_API_KEY="", ANTHROPIC_API_KEY="sk-g"
        ),
        _patched_open([agent, push], []),
        caplog.at_level(logging.WARNING),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "completed", result.error
    assert dict(agent.calls)["agent"] == {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-west-2"}
    assert not any("long-lived API key" in r.message for r in caplog.records)
    sandbox_agent._warned_static_key = False


async def test_a_minted_bedrock_api_key_reaches_only_the_agent_phase() -> None:
    agent = _FakeBackend(outputs={"agent": "using bedrock-key-123\n"})
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    with (
        _settings(
            **_BEDROCK,
            SANDBOX_AGENT_MODEL_PROVIDER="bedrock",
            SANDBOX_AGENT_API_KEY="",
            SANDBOX_AGENT_API_KEY_COMMAND="mint",
        ),
        patch.object(sandbox_agent, "mint_agent_api_key", AsyncMock(return_value="bedrock-key-123")),
        _patched_open([agent, push], []),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "completed", result.error
    envs = dict(agent.calls)
    assert envs["agent"]["AWS_BEARER_TOKEN_BEDROCK"] == "bedrock-key-123"
    assert all("AWS_BEARER_TOKEN_BEDROCK" not in env for phase, env in agent.calls if phase != "agent")
    assert all("AWS_BEARER_TOKEN_BEDROCK" not in env for _, env in push.calls)
    assert "bedrock-key-123" not in result.output_tail


async def test_codex_on_bedrock_writes_its_provider_config_and_exports_no_openai_key() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    with (
        _settings(
            **_BEDROCK,
            SANDBOX_AGENT_PROVIDER="codex",
            SANDBOX_AGENT_MODEL_PROVIDER="bedrock",
            SANDBOX_AGENT_MODEL="amazon-bedrock-runtime/us.openai.gpt-6-sol",
            SANDBOX_AGENT_API_KEY="",
            OPENAI_API_KEY="sk-openai-global",
        ),
        _patched_open([agent, push], []),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "completed", result.error
    assert dict(agent.calls)["agent"] == {"AWS_REGION": "us-west-2", "SEIZU_AGENT_MODEL": "us.openai.gpt-6-sol"}
    assert 'model_provider = "amazon-bedrock-runtime"' in agent.files[sandbox_agent._CODEX_CONFIG_PATH]
    assert sandbox_agent._CODEX_CONFIG_PATH not in push.files


async def test_bedrock_refuses_the_credential_proxy_before_any_sandbox() -> None:
    opens: list[dict[str, Any]] = []
    with _settings(**_BEDROCK, SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=True), _patched_open([], opens):
        result = await run_remediation(**_TARGET)
    assert result.status == "failed"
    assert "runs on E2B only" in (result.error or "")
    assert opens == []


def test_gh_install_fetches_the_sandbox_architecture() -> None:
    script = sandbox_remediation._GH_INSTALL
    assert "uname -m" in script
    assert "linux_${GH_ARCH}.tar.gz" in script
    assert "linux_amd64" not in script


async def test_credential_proxy_keeps_real_key_out_of_the_agent_sandbox() -> None:
    # Proxy mode: a THIRD sandbox runs LiteLLM with the real key; the agent
    # sandbox gets only a virtual key + the proxy's base URL. The real key never
    # touches the agent VM.
    proxy = _FakeBackend()
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    opens: list[dict[str, Any]] = []
    with (
        _settings(SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=True, SANDBOX_AGENT_API_KEY="real-anthropic-key"),
        _patched_open([proxy, agent, push], opens),
    ):
        result = await run_remediation(**_TARGET)

    # Three sandboxes: proxy, agent, push. claude can send a custom header, so
    # the proxy stays PRIVATE (not publicly reachable). It runs from the proxy
    # template as built -- never the agent's -- and nothing is installed into it.
    assert len(opens) == 3
    assert opens[0]["allow_public_traffic"] is False
    assert opens[0]["template"] == "seizu-litellm-proxy:build-1"
    assert opens[1]["template"] == "seizu-agent:build-1"
    assert [p for p, _ in proxy.calls] == ["proxy_start"]
    # Only the LiteLLM config, which is per-run (namespace, budget) and cannot
    # come from an image.
    assert list(proxy.files) == [sandbox_agent.LITELLM_CONFIG_PATH]

    # The REAL key only ever seeds the proxy sandbox; the config caps spend.
    proxy_start_env = dict(proxy.calls)["proxy_start"]
    assert proxy_start_env["PROXY_REAL_KEY"] == "real-anthropic-key"
    assert "max_budget" in proxy.files[sandbox_agent.LITELLM_CONFIG_PATH]

    # The agent gets the proxy's ephemeral master key + the proxy base URL — never
    # the real key — plus the E2B traffic token as a header to reach the private proxy.
    agent_env = next(envs for phase, envs in agent.calls if phase == "agent")
    assert agent_env["ANTHROPIC_API_KEY"].startswith("sk-seizu-")
    assert agent_env["ANTHROPIC_BASE_URL"] == "https://4000-fakesandbox.e2b.app"
    assert agent_env["ANTHROPIC_CUSTOM_HEADERS"] == "e2b-traffic-access-token: e2b-traffic-tok"
    assert "real-anthropic-key" not in agent_env.values()
    assert result.status == "completed"


async def test_credential_proxy_codex_writes_a_private_config() -> None:
    # codex reaches the private proxy via a written ~/.codex/config.toml with an
    # env-referenced traffic-token header — no public fallback.
    proxy = _FakeBackend()
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    opens: list[dict[str, Any]] = []
    with (
        _settings(
            SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=True,
            SANDBOX_AGENT_PROVIDER="codex",
            SANDBOX_AGENT_API_KEY="real-openai-key",
        ),
        _patched_open([proxy, agent, push], opens),
    ):
        result = await run_remediation(**_TARGET)

    assert opens[0]["allow_public_traffic"] is False  # private, not the public fallback
    agent_env = next(envs for phase, envs in agent.calls if phase == "agent")
    assert agent_env["OPENAI_API_KEY"].startswith("sk-seizu-")
    assert agent_env["SEIZU_PROXY_ACCESS_TOKEN"] == "e2b-traffic-tok"
    # The codex config selects the proxy provider and reads the header from env.
    config = agent.files[sandbox_agent._CODEX_CONFIG_PATH]
    assert 'model_provider = "seizu_proxy"' in config
    assert "e2b-traffic-access-token" in config and "real-openai-key" not in config
    assert result.status == "completed"


async def test_credential_proxy_opencode_writes_a_private_config() -> None:
    # opencode reaches the private proxy via an openai-compatible provider config.
    proxy = _FakeBackend()
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    opens: list[dict[str, Any]] = []
    with (
        _settings(
            SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=True,
            SANDBOX_AGENT_PROVIDER="opencode",
            SANDBOX_AGENT_MODEL="deepseek/deepseek-v4-pro",
            SANDBOX_AGENT_API_KEY="real-deepseek-key",
        ),
        _patched_open([proxy, agent, push], opens),
    ):
        result = await run_remediation(**_TARGET)

    assert opens[0]["allow_public_traffic"] is False
    # LiteLLM routes the wildcard model to the deepseek namespace (from the model).
    assert 'model: "deepseek/*"' in proxy.files[sandbox_agent.LITELLM_CONFIG_PATH]
    agent_env = next(envs for phase, envs in agent.calls if phase == "agent")
    # The bare model is routed at the custom provider (no doubled namespace).
    assert agent_env["SEIZU_AGENT_MODEL"] == "seizu_proxy/deepseek-v4-pro"
    config = agent.files[sandbox_agent._OPENCODE_CONFIG_PATH]
    assert '"deepseek-v4-pro"' in config and "deepseek/deepseek-v4-pro" not in config
    assert "e2b-traffic-access-token" in config and "sk-seizu-" in config  # the ephemeral key
    assert "real-deepseek-key" not in config
    assert result.status == "completed"


async def test_credential_proxy_conflicts_with_base_url() -> None:
    with _settings(SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=True, SANDBOX_AGENT_BASE_URL="https://gw"):
        assert "mutually exclusive" in (config_error() or "")


async def test_run_refuses_before_any_sandbox_without_a_proxy_template() -> None:
    # A proxy run creates sandboxes and hands one the real provider key, and
    # nothing installs LiteLLM at run time: with no template it must stop before
    # any of that.
    opens: list[dict[str, Any]] = []
    with (
        _settings(
            SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=True,
            SANDBOX_AGENT_API_KEY="real-anthropic-key",
            SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE="",
        ),
        _patched_open([], opens),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE" in (result.error or "")
    assert opens == []


async def test_run_refuses_before_any_sandbox_without_an_agent_template() -> None:
    opens: list[dict[str, Any]] = []
    with _settings(SANDBOX_AGENT_E2B_TEMPLATE=""), _patched_open([], opens):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "SANDBOX_AGENT_E2B_TEMPLATE" in (result.error or "")
    assert opens == []


_GUARD_TWO_PRS = (
    "SEIZU_PR_EXISTS=https://github.com/org/app/pull/8\nSEIZU_PR_EXISTS=https://github.com/org/app/pull/9\n"
)


async def test_guard_skips_agent_and_push_when_remediations_own_pr_is_open() -> None:
    # The guard finds remediation's own open PR → the agent, extract, and the
    # entire push sandbox never run; the result reports that PR as skipped.
    agent = _FakeBackend(outputs={"guard": _GUARD_TWO_PRS})
    opens: list[dict[str, Any]] = []
    owned = AsyncMock(return_value="https://github.com/org/app/pull/9")
    with (
        _settings(),
        _patched_open([agent], opens),
        patch("reporting.services.remediation_tracking.first_owned_pull_request", owned),
    ):
        result = await run_remediation(**_TARGET)

    assert len(opens) == 1  # push sandbox never opened
    assert [p for p, _ in agent.calls] == ["install", "setup", "guard"]
    assert result.status == "skipped"
    assert result.pr_url == "https://github.com/org/app/pull/9"
    assert owned.await_args.args == (
        "org/app",
        ["https://github.com/org/app/pull/8", "https://github.com/org/app/pull/9"],
    )


async def test_guard_does_not_skip_for_a_pr_someone_else_opened() -> None:
    # A same-named branch someone else opened a PR from must not block the run.
    agent = _FakeBackend(outputs={"guard": _GUARD_TWO_PRS})
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/10\n"})
    with (
        _settings(),
        _patched_open([agent, push], []),
        patch("reporting.services.remediation_tracking.first_owned_pull_request", AsyncMock(return_value=None)),
    ):
        result = await run_remediation(**_TARGET)

    assert "agent" in [p for p, _ in agent.calls]
    assert result.status == "completed"
    assert result.pr_url == "https://github.com/org/app/pull/10"


def test_guard_script_lists_every_open_pr_on_the_branch() -> None:
    guard = sandbox_remediation._GUARD_SCRIPT
    assert "gh pr list --head" in guard
    assert "--state open" in guard
    assert "'.[].url'" in guard  # every match, not just the first
    assert "SEIZU_PR_EXISTS=" in guard
    # A failed lookup fails the phase; it is never read as "no PR".
    assert "|| true" not in guard
    assert "set -euo pipefail" in guard


async def test_a_failed_guard_lookup_stops_the_run_before_the_agent() -> None:
    agent = _FakeBackend(fail_phase="guard")
    opens: list[dict[str, Any]] = []
    with _settings(), _patched_open([agent], opens):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert (result.error or "").startswith("guard phase:")
    assert [p for p, _ in agent.calls] == ["install", "setup", "guard"]
    assert len(opens) == 1  # the push sandbox never opened


async def test_the_push_refuses_to_overwrite_a_branch_a_pr_uses() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "https://github.com/org/app/pull/7\nSEIZU_BRANCH_HAS_PR\n"}, fail_phase="push")
    with _settings(), _patched_open([agent, push], []):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "refusing to overwrite" in (result.error or "")
    assert result.pr_url is None


async def test_a_quoted_branch_marker_from_the_agent_is_not_a_refusal() -> None:
    agent = _FakeBackend(outputs={"agent": "echo SEIZU_BRANCH_HAS_PR\n"})
    push = _FakeBackend(fail_phase="push")
    with _settings(), _patched_open([agent, push], []):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "refusing to overwrite" not in (result.error or "")


async def test_no_secrets_written_to_sandbox_files() -> None:
    backend = _FakeBackend()
    with _settings(), _patched_backend(backend):
        await run_remediation(**_TARGET)

    prompt = backend.files[sandbox_agent.PROMPT_PATH]
    assert "Security boundary" in prompt
    assert "Update requests to 2.32.4" in prompt
    assert "do NOT push" in prompt
    assert _GH_TOKEN not in prompt
    assert _AGENT_KEY not in prompt
    assert _GH_TOKEN not in backend.files[sandbox_remediation.PR_BODY_PATH]


async def test_target_values_reach_scripts_via_env_not_interpolation() -> None:
    backend = _FakeBackend()
    with _settings(), _patched_backend(backend):
        await run_remediation(**_TARGET)

    setup_env = next(envs for phase, envs in backend.calls if phase == "setup")
    assert setup_env["SEIZU_REPO"] == "org/app"
    assert setup_env["SEIZU_BASE_BRANCH"] == "main"
    assert setup_env["SEIZU_BRANCH"] == "seizu/dependency-update/pip-requests"
    # The scripts themselves are fixed constants referencing only env vars.
    assert "$SEIZU_REPO" in sandbox_remediation._SETUP_SCRIPT
    assert "org/app" not in sandbox_remediation._SETUP_SCRIPT


async def test_tokens_masked_in_output_tail() -> None:
    backend = _FakeBackend(outputs={"agent": f"leaked {_GH_TOKEN} and {_AGENT_KEY}\n"})
    with _settings(), _patched_backend(backend):
        result = await run_remediation(**_TARGET)

    assert _GH_TOKEN not in result.output_tail
    assert _AGENT_KEY not in result.output_tail
    assert "***" in result.output_tail


async def test_model_env_only_in_agent_phase_when_configured() -> None:
    backend = _FakeBackend()
    with _settings(SANDBOX_AGENT_MODEL="claude-sonnet-4-6"), _patched_backend(backend):
        await run_remediation(**_TARGET)

    agent_env = next(envs for phase, envs in backend.calls if phase == "agent")
    assert agent_env["ANTHROPIC_MODEL"] == "claude-sonnet-4-6"


async def test_agent_key_falls_back_to_anthropic_key_for_claude() -> None:
    backend = _FakeBackend()
    with (
        _settings(SANDBOX_AGENT_API_KEY=""),
        patch("reporting.settings.ANTHROPIC_API_KEY", "anthropic-fallback"),
        _patched_backend(backend),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "completed"
    agent_env = next(envs for phase, envs in backend.calls if phase == "agent")
    assert agent_env["ANTHROPIC_API_KEY"] == "anthropic-fallback"


async def test_agent_key_command_mints_per_run_key() -> None:
    """SANDBOX_AGENT_API_KEY_COMMAND stdout becomes the run's key — the
    short-lived-credential path; it takes precedence over the static key."""
    backend = _FakeBackend()
    with (
        _settings(SANDBOX_AGENT_API_KEY_COMMAND="printf per-run-key"),
        _patched_backend(backend),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "completed"
    agent_env = next(envs for phase, envs in backend.calls if phase == "agent")
    assert agent_env["ANTHROPIC_API_KEY"] == "per-run-key"


async def test_agent_key_command_failure_fails_the_run() -> None:
    backend = _FakeBackend()
    with _settings(SANDBOX_AGENT_API_KEY_COMMAND="exit 1"), _patched_backend(backend):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "agent API key unavailable" in (result.error or "")
    assert backend.calls == []


async def test_agent_base_url_exported_to_agent_phase() -> None:
    backend = _FakeBackend()
    with (
        _settings(SANDBOX_AGENT_BASE_URL="https://llm-gateway.internal"),
        _patched_backend(backend),
    ):
        await run_remediation(**_TARGET)

    agent_env = next(envs for phase, envs in backend.calls if phase == "agent")
    assert agent_env["ANTHROPIC_BASE_URL"] == "https://llm-gateway.internal"


async def test_a_self_hosted_backend_installs_the_tools_itself() -> None:
    # A self-hosted backend ignores templates (open_backend drops them), so no
    # template is required there, and the install phase provides gh and the CLI.
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    with (
        _settings(SANDBOX_AGENT_E2B_TEMPLATE="", SANDBOX_DOMAIN="sandbox.internal"),
        _patched_open([agent, push], []),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "completed"
    assert [p for p, _ in agent.calls][0] == "install"
    assert [p for p, _ in push.calls][0] == "push_install"


async def test_codex_provider_sets_both_api_key_envs() -> None:
    backend = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/9\n"})
    with _settings(SANDBOX_AGENT_PROVIDER="codex"), _patched_backend(backend):
        result = await run_remediation(**_TARGET)

    agent_env = next(envs for phase, envs in backend.calls if phase == "agent")
    # codex reads OPENAI_API_KEY and also documents CODEX_API_KEY — set both.
    assert agent_env["OPENAI_API_KEY"] == _AGENT_KEY
    assert agent_env["CODEX_API_KEY"] == _AGENT_KEY
    # Still no GitHub token in the agent phase.
    assert "GH_TOKEN" not in agent_env
    assert result.status == "completed"


async def test_codex_falls_back_to_global_openai_key() -> None:
    # codex must fall back to the global OPENAI_API_KEY (not ANTHROPIC), matching
    # the provider-global fallback the docs promise.
    backend = _FakeBackend()
    with (
        _settings(SANDBOX_AGENT_PROVIDER="codex", SANDBOX_AGENT_API_KEY=""),
        patch("reporting.settings.OPENAI_API_KEY", "global-openai-key"),
        _patched_backend(backend),
    ):
        result = await run_remediation(**_TARGET)

    agent_env = next(envs for phase, envs in backend.calls if phase == "agent")
    assert agent_env["OPENAI_API_KEY"] == "global-openai-key"
    assert result.status == "completed"


async def test_every_provider_runs_on_the_one_agent_template() -> None:
    # The agent image carries every CLI, so the provider does not pick the image.
    for provider in ("codex", "opencode"):
        opens: list[dict[str, Any]] = []
        with (
            _settings(SANDBOX_AGENT_PROVIDER=provider, SANDBOX_AGENT_MODEL="deepseek/deepseek-v4-pro"),
            _patched_open([], opens),
        ):
            await run_remediation(**_TARGET)
        assert opens[0]["template"] == "seizu-agent:build-1"


async def test_install_command_is_idempotent() -> None:
    # Guarded with `command -v` so the agent image's CLI is not reinstalled.
    for provider in sandbox_agent.PROVIDERS.values():
        assert provider.install_cmd.startswith("command -v ")


# ---------------------------------------------------------------------------
# opencode (multi-provider — e.g. DeepSeek)
# ---------------------------------------------------------------------------


async def test_opencode_deepseek_sets_provider_key_env_and_model() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/5\n"})
    opens: list[dict[str, Any]] = []
    with (
        _settings(SANDBOX_AGENT_PROVIDER="opencode", SANDBOX_AGENT_MODEL="deepseek/deepseek-v4-pro"),
        _patched_open([agent, push], opens),
    ):
        result = await run_remediation(**_TARGET)

    agent_env = next(envs for phase, envs in agent.calls if phase == "agent")
    # The model provider prefix selects the key env opencode reads.
    assert agent_env["DEEPSEEK_API_KEY"] == _AGENT_KEY
    # opencode takes the model as a --model flag, passed via env.
    assert agent_env["SEIZU_AGENT_MODEL"] == "deepseek/deepseek-v4-pro"
    # Still no GitHub token in the agent phase, and no unrelated provider keys.
    assert "GH_TOKEN" not in agent_env
    assert "ANTHROPIC_API_KEY" not in agent_env
    assert opens[0]["template"] == "seizu-agent:build-1"
    assert result.status == "completed"


async def test_opencode_falls_back_to_global_provider_key() -> None:
    # Parity with the chat assistant: an operator who already set DEEPSEEK_API_KEY
    # for chat needs no remediation-specific key.
    backend = _FakeBackend()
    with (
        _settings(
            SANDBOX_AGENT_PROVIDER="opencode",
            SANDBOX_AGENT_MODEL="deepseek/deepseek-reasoner",
            SANDBOX_AGENT_API_KEY="",
        ),
        patch("reporting.settings.DEEPSEEK_API_KEY", "global-deepseek-key"),
        _patched_backend(backend),
    ):
        result = await run_remediation(**_TARGET)

    agent_env = next(envs for phase, envs in backend.calls if phase == "agent")
    assert agent_env["DEEPSEEK_API_KEY"] == "global-deepseek-key"
    assert result.status == "completed"


def test_opencode_requires_a_model() -> None:
    with _settings(SANDBOX_AGENT_PROVIDER="opencode", SANDBOX_AGENT_MODEL=""):
        assert "requires SANDBOX_AGENT_MODEL" in (config_error() or "")


def test_opencode_rejects_unsupported_model_provider() -> None:
    with _settings(SANDBOX_AGENT_PROVIDER="opencode", SANDBOX_AGENT_MODEL="frobnicator/x"):
        assert "not supported" in (config_error() or "")


async def test_opencode_run_command_is_headless() -> None:
    provider = sandbox_agent.PROVIDERS["opencode"]
    run_cmd = provider.run_cmd
    assert 'opencode run --model "$SEIZU_AGENT_MODEL"' in run_cmd
    assert sandbox_agent.PROMPT_PATH in run_cmd
    # Blanket-approval config so the headless run never stalls on a prompt...
    assert '"permission":"allow"' in run_cmd
    assert "opencode.json" in run_cmd
    # ...written to the repo but kept out of the PR.
    assert ".git/info/exclude" in run_cmd


async def test_github_enterprise_host() -> None:
    backend = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.example.com/org/app/pull/7\n"})
    with _settings(REMEDIATION_GITHUB_HOST="github.example.com"), _patched_backend(backend):
        result = await run_remediation(**_TARGET)

    setup_env = next(envs for phase, envs in backend.calls if phase == "setup")
    push_env = next(envs for phase, envs in backend.calls if phase == "push")
    assert setup_env["SEIZU_GITHUB_HOST"] == "github.example.com"
    # setup runs `gh auth setup-git` for the clone, so it needs the GHES gh env too.
    assert setup_env["GH_HOST"] == "github.example.com"
    assert setup_env["GH_ENTERPRISE_TOKEN"] == _GH_TOKEN
    assert push_env["GH_HOST"] == "github.example.com"
    assert push_env["GH_ENTERPRISE_TOKEN"] == _GH_TOKEN
    # The PR URL marker is parsed host-agnostically.
    assert result.pr_url == "https://github.example.com/org/app/pull/7"


# ---------------------------------------------------------------------------
# Fork mode (REMEDIATION_USE_FORK)
# ---------------------------------------------------------------------------


def _patched_fork(mock: AsyncMock) -> Any:
    return patch("reporting.services.remediation_tracking.ensure_fork", mock)


async def test_fork_mode_pushes_to_the_fork_and_opens_a_cross_repo_pr() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/8\n"})
    ensure = AsyncMock(return_value="seizu-bot/app")
    with _settings(REMEDIATION_USE_FORK=True), _patched_fork(ensure), _patched_open([agent, push], []):
        result = await run_remediation(**_TARGET)

    # The fork is ensured worker-side (never from a sandbox), under the token
    # user's account when no org is configured.
    ensure.assert_awaited_once_with("org/app", org="")
    push_env = dict(push.calls)["push"]
    assert push_env["SEIZU_FORK_REPO"] == "seizu-bot/app"
    assert push_env["SEIZU_HEAD_REPO"] == "seizu-bot/app"
    assert push_env["SEIZU_REPO"] == "org/app"  # the PR still targets upstream
    # The agent phase is unchanged — still no GitHub token, no fork knowledge.
    assert dict(agent.calls)["agent"] == {"ANTHROPIC_API_KEY": _AGENT_KEY}
    assert result.status == "completed"
    assert result.pr_url == "https://github.com/org/app/pull/8"


async def test_fork_org_is_forwarded_to_ensure_fork() -> None:
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/8\n"})
    ensure = AsyncMock(return_value="bots-inc/app")
    with (
        _settings(REMEDIATION_USE_FORK=True, REMEDIATION_FORK_ORG="bots-inc"),
        _patched_fork(ensure),
        _patched_open([_FakeBackend(), push], []),
    ):
        result = await run_remediation(**_TARGET)
    ensure.assert_awaited_once_with("org/app", org="bots-inc")
    assert result.status == "completed"


async def test_direct_mode_never_touches_forks() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/8\n"})
    ensure = AsyncMock()
    with _settings(), _patched_fork(ensure), _patched_open([agent, push], []):
        await run_remediation(**_TARGET)

    ensure.assert_not_awaited()
    push_env = dict(push.calls)["push"]
    assert "SEIZU_FORK_REPO" not in push_env
    assert push_env["SEIZU_HEAD_REPO"] == "org/app"  # PR branch lives upstream


async def test_fork_failure_fails_the_run_before_any_sandbox() -> None:
    opens: list[dict[str, Any]] = []
    ensure = AsyncMock(side_effect=RuntimeError(f"403 forbidden for {_GH_TOKEN}"))
    with _settings(REMEDIATION_USE_FORK=True), _patched_fork(ensure), _patched_open([], opens):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "could not ensure a fork of org/app" in (result.error or "")
    assert _GH_TOKEN not in (result.error or "")  # masked like all run errors
    assert opens == []


async def test_fork_name_from_the_api_is_validated_before_reaching_shell() -> None:
    opens: list[dict[str, Any]] = []
    ensure = AsyncMock(return_value="bot/app; rm -rf /")
    with _settings(REMEDIATION_USE_FORK=True), _patched_fork(ensure), _patched_open([], opens):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "invalid fork repo" in (result.error or "")
    assert opens == []


async def test_fork_mode_fix_clones_and_pushes_the_pr_branch_on_the_fork() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    ensure = AsyncMock(return_value="seizu-bot/app")
    with _settings(REMEDIATION_USE_FORK=True), _patched_fork(ensure), _patched_open([agent, push], []):
        result = await run_ci_fix(**_FIX_TARGET)

    # Both the agent-sandbox clone and the fresh push-sandbox clone target the
    # fork — that is where the PR branch lives in fork mode.
    assert dict(agent.calls)["setup"]["SEIZU_HEAD_REPO"] == "seizu-bot/app"
    push_env = dict(push.calls)["push"]
    assert push_env["SEIZU_HEAD_REPO"] == "seizu-bot/app"
    assert push_env["SEIZU_REPO"] == "org/app"  # PR lookup stays on upstream
    assert result.status == "completed"
    assert result.pushed is True


async def test_ci_fix_explicit_head_repo_overrides_current_fork_setting() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    ensure = AsyncMock()
    with _settings(REMEDIATION_USE_FORK=False), _patched_fork(ensure), _patched_open([agent, push], []):
        result = await run_ci_fix(**_FIX_TARGET, head_repo="seizu-bot/app")

    assert dict(agent.calls)["setup"]["SEIZU_HEAD_REPO"] == "seizu-bot/app"
    assert dict(push.calls)["push"]["SEIZU_HEAD_REPO"] == "seizu-bot/app"
    ensure.assert_not_awaited()
    assert result.status == "completed"


def test_push_script_fork_branch_is_cross_repo() -> None:
    push = sandbox_remediation._PUSH_SCRIPT
    # Fork mode pushes the branch to the fork remote and opens the PR on the
    # target repo with a fork-owner-qualified head.
    assert "REMOTE=fork" in push
    assert 'HEAD_OWNER="${SEIZU_FORK_REPO%%/*}"' in push
    assert 'PR_HEAD="$HEAD_OWNER:$SEIZU_BRANCH"' in push
    # The fork's base branch is synced first so the shallow push finds its
    # ancestor objects server-side.
    assert "merge-upstream" in push
    # PR creation and the exists-fallback always address the target repo
    # explicitly (two remotes exist in fork mode), by the same qualified head:
    # a bare branch name finds no PR whose head is on a fork.
    assert 'gh pr create --repo "$SEIZU_REPO"' in push
    assert 'gh pr view "$PR_HEAD" --repo "$SEIZU_REPO"' in push
    assert "$GH_TOKEN" not in push


def test_fix_scripts_clone_the_head_repo_and_look_up_the_pr_on_the_target() -> None:
    assert "$SEIZU_HEAD_REPO" in sandbox_remediation._FIX_SETUP_SCRIPT
    assert "$SEIZU_HEAD_REPO" in sandbox_remediation._FIX_PUSH_SCRIPT
    assert '--repo "$SEIZU_REPO"' in sandbox_remediation._FIX_PUSH_SCRIPT


# ---------------------------------------------------------------------------
# Configuration and target validation
# ---------------------------------------------------------------------------


def test_config_error_cases() -> None:
    # There is no enable flag: fully configured means enabled.
    with _settings():
        assert config_error() is None
    with _settings(SANDBOX_AGENT_PROVIDER="gemini-cli"):
        assert "unknown sandbox agent provider" in (config_error() or "")
    with _settings(SANDBOX_AGENT_API_KEY=""), patch("reporting.settings.ANTHROPIC_API_KEY", ""):
        assert "no API key" in (config_error() or "")
    # A key-mint command satisfies the API key requirement on its own.
    with (
        _settings(SANDBOX_AGENT_API_KEY="", SANDBOX_AGENT_API_KEY_COMMAND="printf k"),
        patch("reporting.settings.ANTHROPIC_API_KEY", ""),
    ):
        assert config_error() is None
    with _settings(REMEDIATION_GITHUB_TOKEN=""):
        assert "REMEDIATION_GITHUB_TOKEN" in (config_error() or "")


@pytest.mark.parametrize(
    "repo,base_branch,branch_name",
    [
        ("x; rm -rf /", "main", "fix"),
        ("org/app/extra", "main", "fix"),
        ("$(whoami)/app", "main", "fix"),
        ("org/app", "main; curl evil", "fix"),
        ("org/app", "-oProxyCommand=evil", "fix"),
        ("org/app", "main", "a..b"),
        ("org/app", "main", "fix`id`"),
    ],
)
def test_validate_target_rejects_unsafe_values(repo: str, base_branch: str, branch_name: str) -> None:
    assert validate_target(repo, base_branch, branch_name) is not None


async def test_run_fails_closed_when_unconfigured() -> None:
    backend = _FakeBackend()
    with _settings(REMEDIATION_GITHUB_TOKEN=""), _patched_backend(backend):
        result = await run_remediation(**_TARGET)
    assert result.status == "failed"
    assert "REMEDIATION_GITHUB_TOKEN" in (result.error or "")
    assert backend.calls == []


async def test_run_fails_closed_on_invalid_target() -> None:
    backend = _FakeBackend()
    with _settings(), _patched_backend(backend):
        result = await run_remediation(**{**_TARGET, "repo": "x; rm -rf /"})
    assert result.status == "failed"
    assert "invalid repo" in (result.error or "")
    assert backend.calls == []


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------


async def test_phase_failure_returns_masked_output() -> None:
    backend = _FakeBackend(outputs={"agent": f"partial with {_GH_TOKEN}\n"}, fail_phase="agent")
    with _settings(), _patched_backend(backend):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert _GH_TOKEN not in (result.error or "")
    assert _GH_TOKEN not in result.output_tail
    assert "partial with" in result.output_tail
    # The push phase never ran after the agent failed.
    assert [phase for phase, _ in backend.calls] == ["install", "setup", "guard", "agent"]


async def test_failure_names_the_phase_that_failed() -> None:
    # The sandbox provider's own message is a bare "command exited with code N",
    # which does not say what was running — so the result names the phase.
    backend = _FakeBackend(fail_phase="setup")
    with _settings(), _patched_backend(backend):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert (result.error or "").startswith("setup phase: ")


async def test_sandbox_creation_failure_names_the_sandbox_not_the_last_command() -> None:
    # A bad template (or any create failure) fails between commands. Blaming it
    # on whatever ran last in the *previous* sandbox is worse than useless.
    agent = _FakeBackend()

    opened: list[dict[str, Any]] = []

    @asynccontextmanager
    async def _ctx(**kwargs: Any):  # type: ignore[misc]
        opened.append(kwargs)
        if len(opened) == 2:  # the push sandbox
            raise RuntimeError("template not found")
        yield agent

    with _settings(), _patch_open_backend(_ctx):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert (result.error or "").startswith("push_sandbox phase: ")


async def test_proxy_sandbox_creation_failure_is_attributed_to_the_proxy() -> None:
    # The likeliest failure of the new template setting: it names a template
    # that does not exist, so the proxy sandbox never gets created.
    @asynccontextmanager
    async def _ctx(**kwargs: Any):  # type: ignore[misc]
        raise RuntimeError("template 'seizu-litellm-proxy' not found")
        yield  # pragma: no cover - unreachable, keeps this a generator

    with (
        _settings(
            SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=True,
            SANDBOX_AGENT_API_KEY="real-anthropic-key",
        ),
        _patch_open_backend(_ctx),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert (result.error or "").startswith("proxy_sandbox phase: ")


async def test_command_timeout_reports_its_own_bound_not_the_run_deadline() -> None:
    # The proxy phases carry fixed bounds far below REMEDIATION_TIMEOUT_SECONDS,
    # so reporting the run-wide deadline would name a duration that never
    # elapsed.
    proxy = _FakeBackend()

    async def _timeout(cmd: str, *, timeout_seconds: int, on_output: Any, envs: Any = None) -> str:
        raise TimeoutError()

    proxy.run_bash_streaming = _timeout  # type: ignore[method-assign]
    with (
        _settings(
            SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=True,
            SANDBOX_AGENT_API_KEY="real-anthropic-key",
            REMEDIATION_TIMEOUT_SECONDS=1800,
        ),
        _patched_open([proxy], []),
    ):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    error = result.error or ""
    assert error.startswith("proxy_start phase: ")
    assert f"{sandbox_agent._PROXY_START_TIMEOUT_SECONDS}s" in error
    assert "1800s" not in error


async def test_failure_with_an_empty_message_still_reports_something() -> None:
    # A command failure whose exception carries no message (the provider puts
    # the detail on stdout) must not produce an empty error field.
    backend = _FakeBackend()
    backend.run_bash_streaming = AsyncMock(side_effect=RuntimeError(""))  # type: ignore[method-assign]
    with _settings(), _patched_backend(backend):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert (result.error or "") == "install phase: RuntimeError"


async def test_no_changes_committed_is_a_distinct_error() -> None:
    # The extract phase (agent sandbox) detects an empty diff and exits; the
    # push sandbox never opens.
    agent = _FakeBackend(outputs={"extract": "SEIZU_NO_CHANGES\n"}, fail_phase="extract")
    opens: list[dict[str, Any]] = []
    with _settings(), _patched_open([agent], opens):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "committed no changes" in (result.error or "")
    assert len(opens) == 1  # no push sandbox


async def test_timeout_returns_failed_result() -> None:
    backend = _FakeBackend()
    backend.run_bash_streaming = AsyncMock(side_effect=TimeoutError())  # type: ignore[method-assign]
    with _settings(), _patched_backend(backend):
        result = await run_remediation(**_TARGET)

    assert result.status == "failed"
    assert "timed out" in (result.error or "")


async def test_on_progress_called_for_output_chunks() -> None:
    backend = _FakeBackend()
    progress = MagicMock()
    with _settings(), _patched_backend(backend):
        await run_remediation(**_TARGET, on_progress=progress)
    # One chunk per phase at minimum.
    assert progress.call_count >= 4


# ---------------------------------------------------------------------------
# Script invariants
# ---------------------------------------------------------------------------


def test_setup_authenticates_via_gh_with_no_token_in_url() -> None:
    setup = sandbox_remediation._SETUP_SCRIPT
    # Auth is delegated to gh's own credential helper (correctly quoted by gh),
    # not a hand-rolled inline helper.
    assert "gh auth setup-git" in setup
    assert "credential.helper='!f" not in setup
    # The token is never interpolated into the clone URL or the script.
    assert "$GH_TOKEN" not in setup
    assert "GH_TOKEN@" not in setup
    # Host comes from env (GitHub Enterprise support), never hardcoded.
    assert "$SEIZU_GITHUB_HOST" in setup
    assert "github.com" not in setup


def test_extract_script_detects_no_changes_and_emits_patch() -> None:
    extract = sandbox_remediation._EXTRACT_SCRIPT
    assert "SEIZU_NO_CHANGES" in extract
    assert "git diff --binary" in extract
    assert "base64" in extract
    assert sandbox_remediation.CHANGES_B64_PATH in extract
    # The extract phase must never carry the token.
    assert "$GH_TOKEN" not in extract


def test_push_script_applies_patch_in_a_fresh_clone_and_reports_pr_url() -> None:
    push = sandbox_remediation._PUSH_SCRIPT
    # The push sandbox clones FRESH (never ran the agent) and applies the patch.
    assert "git clone" in push
    assert "git apply" in push
    assert sandbox_remediation.CHANGES_B64_PATH in push
    # Squash into one deterministic commit (enforces no-CVE in the commit message).
    assert "git commit" in push
    assert "SEIZU_PR_URL=" in push
    assert "gh pr create" in push
    assert "gh auth setup-git" in push
    # Never a bare force push: an absent branch is only created (empty lease),
    # and an existing one is replaced only at the commit observed, and only
    # when no pull request uses it.
    assert "git push --force " not in push
    assert 'git push --force-with-lease="refs/heads/$SEIZU_BRANCH:$EXISTING"' in push
    assert 'git ls-remote "$REMOTE" "refs/heads/$SEIZU_BRANCH"' in push
    assert "--state all" in push
    assert "SEIZU_BRANCH_HAS_PR" in push
    # gh's helper supplies auth; the token is never in the push command.
    assert "$GH_TOKEN" not in push
    # The agent-written title file wins over the fallback env title.
    assert sandbox_remediation.PR_TITLE_PATH in push
    assert '"$SEIZU_PR_TITLE"' in push
    # No CVE scrubbing — the policy is left to the agent prompt (CVEs are public).
    assert "sed" not in push


def test_push_install_has_no_agent_cli_or_npm() -> None:
    # The push sandbox installs only gh — never npm/agent/test code runs there.
    assert "npm" not in sandbox_remediation._PUSH_INSTALL
    assert "gh" in sandbox_remediation._PUSH_INSTALL
    # Pinned, checksum-verified gh (no "latest").
    assert "sha256sum -c" in sandbox_remediation._GH_INSTALL
    assert "releases/latest" not in sandbox_remediation._GH_INSTALL


def test_gh_install_supports_independent_sha256_pin() -> None:
    # When REMEDIATION_GH_SHA256 is set, gh is verified against that out-of-band
    # digest; otherwise against the release's own checksums.
    assert "SEIZU_GH_SHA256" in sandbox_remediation._GH_INSTALL
    assert "gh_checksums.txt" in sandbox_remediation._GH_INSTALL  # fallback path


async def test_gh_version_is_a_setting_that_reaches_the_install_phases() -> None:
    # The version is env-driven (REMEDIATION_GH_VERSION), not hardcoded in the script.
    assert "${SEIZU_GH_VERSION}" in sandbox_remediation._GH_INSTALL
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    with _settings(REMEDIATION_GH_VERSION="2.99.9"), _patched_open([agent, push], []):
        await run_remediation(**_TARGET)
    assert dict(agent.calls)["install"]["SEIZU_GH_VERSION"] == "2.99.9"
    assert dict(push.calls)["push_install"]["SEIZU_GH_VERSION"] == "2.99.9"


async def test_gh_sha256_digest_reaches_the_install_phases() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    opens: list[dict[str, Any]] = []
    with _settings(REMEDIATION_GH_SHA256="abc123"), _patched_open([agent, push], opens):
        await run_remediation(**_TARGET)

    assert dict(agent.calls)["install"]["SEIZU_GH_SHA256"] == "abc123"
    assert dict(push.calls)["push_install"]["SEIZU_GH_SHA256"] == "abc123"


async def test_gh_sha256_absent_by_default() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    with _settings(), _patched_open([agent, push], []):
        await run_remediation(**_TARGET)
    # Empty setting → no SEIZU_GH_SHA256 (falls back to release checksums).
    assert "SEIZU_GH_SHA256" not in dict(agent.calls)["install"]


async def test_warns_when_using_a_long_lived_agent_key(caplog: pytest.LogCaptureFixture) -> None:
    # A static key (no key-mint command) is exposed to untrusted repo code — warn.
    sandbox_agent._warned_static_key = False
    try:
        agent = _FakeBackend()
        push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
        with (
            _settings(SANDBOX_AGENT_API_KEY_COMMAND=""),
            _patched_open([agent, push], []),
            caplog.at_level(logging.WARNING),
        ):
            await run_remediation(**_TARGET)
        assert any("long-lived API key" in r.message for r in caplog.records)
    finally:
        sandbox_agent._warned_static_key = False


async def test_each_phase_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/1\n"})
    with _settings(), _patched_open([agent, push], []), caplog.at_level(logging.INFO):
        await run_remediation(**_TARGET)

    records = [r for r in caplog.records if r.message == "Remediation phase starting"]
    assert [r.phase for r in records] == ["install", "setup", "guard", "agent", "extract", "push_install", "push"]
    assert all(r.mode == "create" and r.repo == "org/app" for r in records)


async def test_fix_mode_phases_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    with _settings(), _patched_open([agent, push], []), caplog.at_level(logging.INFO):
        await run_ci_fix(**_FIX_TARGET)

    records = [r for r in caplog.records if r.message == "Remediation phase starting"]
    assert [r.phase for r in records] == ["install", "setup", "agent", "extract", "push_install", "push"]
    assert all(r.mode == "fix" for r in records)


def test_agent_scripts_read_prompt_from_file() -> None:
    for provider in sandbox_agent.PROVIDERS.values():
        assert sandbox_agent.PROMPT_PATH in provider.run_cmd


def test_result_dataclass_defaults() -> None:
    result = RemediationRunResult(status="failed", error="x")
    assert result.pr_url is None
    assert result.output_tail == ""
    assert result.pushed is False
    assert result.comment_body == ""


# ---------------------------------------------------------------------------
# PR body prompt (create mode)
# ---------------------------------------------------------------------------


async def test_pr_body_instructions_require_verification_and_change_rationale() -> None:
    # The PR body must say how compatibility was verified, state explicitly when
    # no code changes were needed (and why), and justify each code change made.
    backend = _FakeBackend()
    with _settings(), _patched_backend(backend):
        await run_remediation(**_TARGET)

    prompt = " ".join(backend.files[sandbox_agent.PROMPT_PATH].split())
    assert "How you verified compatibility" in prompt
    assert "searched this codebase for usages" in prompt
    assert "If NO code changes were needed, say so explicitly and why" in prompt
    assert "If code changes WERE needed, explain each one" in prompt
    assert "anything you could not verify" in prompt


# ---------------------------------------------------------------------------
# CI fix mode (run_ci_fix against an existing PR)
# ---------------------------------------------------------------------------

_FIX_TARGET: dict[str, Any] = {
    "repo": "org/app",
    "base_branch": "main",
    "branch_name": "seizu/dependency-update/pip-requests-2.32.4",
    "prompt": "Triage the failing CI checks",
    "commit_title": "Fix CI failures for the requests update",
}


class _CommentingBackend(_FakeBackend):
    """Simulates an agent that writes the PR-comment file during its phase."""

    def __init__(self, comment: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._comment = comment

    async def run_bash_streaming(
        self, cmd: str, *, timeout_seconds: int, on_output: Any, envs: dict[str, str] | None = None
    ) -> str:
        output = await super().run_bash_streaming(cmd, timeout_seconds=timeout_seconds, on_output=on_output, envs=envs)
        if _phase_of(cmd) == "agent":
            self.files[sandbox_remediation.PR_COMMENT_PATH] = self._comment
        return output


async def test_ci_fix_pushes_new_commits_with_same_token_isolation() -> None:
    # Fix mode keeps THE invariant: agent phase never sees the GitHub token;
    # the push happens from a separate fresh sandbox. No guard phase (the PR
    # is known to exist), and the push is a fast-forward with a commit title.
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    opens: list[dict[str, Any]] = []
    with _settings(), _patched_open([agent, push], opens):
        result = await run_ci_fix(**_FIX_TARGET)

    assert len(opens) == 2
    assert [p for p, _ in agent.calls] == ["install", "setup", "agent", "extract"]  # no guard
    assert [p for p, _ in push.calls] == ["push_install", "push"]
    envs = dict(agent.calls)
    assert envs["setup"]["GH_TOKEN"] == _GH_TOKEN  # pre-agent clone, trusted
    assert envs["agent"] == {"ANTHROPIC_API_KEY": _AGENT_KEY}
    assert "GH_TOKEN" not in envs["extract"]
    push_env = dict(push.calls)["push"]
    assert push_env["GH_TOKEN"] == _GH_TOKEN
    assert push_env["SEIZU_COMMIT_TITLE"] == _FIX_TARGET["commit_title"]
    assert opens[1]["template"] == "seizu-agent:build-1"  # a fresh sandbox of the agent template

    assert result.status == "completed"
    assert result.pushed is True
    assert result.comment_body == ""
    assert result.pr_url == "https://github.com/org/app/pull/42"


async def test_ci_fix_comment_only_skips_the_push_sandbox() -> None:
    # No new commits + a comment file → the failures were judged unrelated;
    # nothing to push, the comment text is returned for the WORKER to post.
    agent = _CommentingBackend(
        "The failing check is flaky and also fails on main.",
        outputs={"extract": "SEIZU_NO_NEW_COMMITS\n"},
    )
    opens: list[dict[str, Any]] = []
    with _settings(), _patched_open([agent], opens):
        result = await run_ci_fix(**_FIX_TARGET)

    assert len(opens) == 1  # push sandbox never opened
    assert result.status == "completed"
    assert result.pushed is False
    assert result.comment_body == "The failing check is flaky and also fails on main."
    assert result.pr_url is None


async def test_ci_fix_fails_when_agent_produces_nothing() -> None:
    agent = _FakeBackend(outputs={"extract": "SEIZU_NO_NEW_COMMITS\n"})
    with _settings(), _patched_backend(agent):
        result = await run_ci_fix(**_FIX_TARGET)

    assert result.status == "failed"
    assert "neither committed fixes nor wrote a PR comment" in (result.error or "")


async def test_ci_fix_comment_is_masked() -> None:
    agent = _CommentingBackend(f"see {_GH_TOKEN}", outputs={"extract": "SEIZU_NO_NEW_COMMITS\n"})
    with _settings(), _patched_backend(agent):
        result = await run_ci_fix(**_FIX_TARGET)
    assert _GH_TOKEN not in result.comment_body
    assert "***" in result.comment_body


async def test_ci_fix_prompt_has_fix_footer_and_no_pr_body_instructions() -> None:
    agent = _FakeBackend()
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    with _settings(), _patched_open([agent, push], []):
        await run_ci_fix(**_FIX_TARGET)

    prompt = " ".join(agent.files[sandbox_agent.PROMPT_PATH].split())
    assert "Security boundary" in prompt
    assert "Triage the failing CI checks" in prompt
    assert "pull request branch" in prompt
    assert sandbox_remediation.PR_COMMENT_PATH in prompt
    assert "do NOT push" in prompt
    assert "do not try to comment on the pull request yourself" in prompt
    # Create-mode PR title/body instructions do not apply to a fix run.
    assert sandbox_remediation.PR_TITLE_PATH not in prompt
    assert sandbox_remediation.PR_BODY_PATH not in prompt
    # The comment placeholder was written so reading it back never errors.
    assert agent.files[sandbox_remediation.PR_COMMENT_PATH] == ""


async def test_ci_fix_fails_closed_when_unconfigured_or_invalid() -> None:
    backend = _FakeBackend()
    with _settings(REMEDIATION_GITHUB_TOKEN=""), _patched_backend(backend):
        result = await run_ci_fix(**_FIX_TARGET)
    assert result.status == "failed"
    assert backend.calls == []
    with _settings(), _patched_backend(backend):
        result = await run_ci_fix(**{**_FIX_TARGET, "branch_name": "a..b"})
    assert result.status == "failed"
    assert backend.calls == []
    with _settings(), _patched_backend(backend):
        result = await run_ci_fix(**_FIX_TARGET, head_repo="bot/app; touch /tmp/pwned")
    assert "invalid PR head repo" in (result.error or "")
    assert backend.calls == []


def test_fix_setup_script_checks_out_the_existing_pr_branch() -> None:
    setup = sandbox_remediation._FIX_SETUP_SCRIPT
    # Clone the PR branch itself — never create a new branch, never touch base.
    assert '--branch "$SEIZU_BRANCH"' in setup
    assert "git checkout -b" not in setup
    assert "$SEIZU_BASE_BRANCH" not in setup
    assert "gh auth setup-git" in setup
    assert "github.com" not in setup


def test_fix_extract_script_diffs_only_new_commits() -> None:
    extract = sandbox_remediation._FIX_EXTRACT_SCRIPT
    # Diff against the remote PR-branch tip (only the agent's commits) — NOT
    # against base, so a base branch that advanced can't leak reverted commits.
    assert "origin/$SEIZU_BRANCH..HEAD" in extract
    assert "SEIZU_NO_NEW_COMMITS" in extract
    assert "$GH_TOKEN" not in extract


def test_fix_push_script_fast_forwards_without_force_or_pr_create() -> None:
    push = sandbox_remediation._FIX_PUSH_SCRIPT
    assert "git clone" in push and "git apply" in push
    assert "gh pr create" not in push  # the PR already exists
    assert "--force" not in push  # fast-forward only; a race fails loudly
    assert "gh pr view" in push and "SEIZU_PR_URL=" in push
    assert "$GH_TOKEN" not in push


# ---------------------------------------------------------------------------
# Conflict mode: rebuild an existing PR's change on its moved base branch
# ---------------------------------------------------------------------------

_HEAD_SHA = "a" * 40
_BASE_SHA = "b" * 40
_CONFLICT_TARGET: dict[str, Any] = {
    "repo": "org/app",
    "base_branch": "main",
    "branch_name": "seizu/dependency-update/pip-requests-2.32.4",
    "head_repo": "seizu-bot/app",
    "expected_head_sha": _HEAD_SHA,
    "prompt": "Resolve the conflicts.",
    "commit_title": "Bump requests from 2.31.0 to 2.32.4",
}
_CONFLICTED_SETUP = f"SEIZU_BASE_SHA={_BASE_SHA}\nConflicting files:\nuv.lock\n"


async def test_conflict_fix_keeps_the_token_out_of_the_agent_and_pushes_from_a_fresh_sandbox() -> None:
    agent = _FakeBackend(outputs={"setup": _CONFLICTED_SETUP})
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    opens: list[dict[str, Any]] = []
    with _settings(), _patched_open([agent, push], opens):
        result = await run_conflict_fix(**_CONFLICT_TARGET)

    assert len(opens) == 2
    assert [p for p, _ in agent.calls] == ["install", "setup", "agent", "extract"]
    assert [p for p, _ in push.calls] == ["push_install", "push"]
    envs = dict(agent.calls)
    assert envs["setup"]["GH_TOKEN"] == _GH_TOKEN  # before any untrusted code
    assert envs["setup"]["SEIZU_EXPECTED_HEAD"] == _HEAD_SHA
    assert envs["setup"]["SEIZU_HEAD_REPO"] == "seizu-bot/app"
    assert envs["agent"] == {"ANTHROPIC_API_KEY": _AGENT_KEY}
    assert "GH_TOKEN" not in envs["extract"]
    push_env = dict(push.calls)["push"]
    assert push_env["GH_TOKEN"] == _GH_TOKEN
    assert push_env["SEIZU_BASE_SHA"] == _BASE_SHA  # the base the change was rebuilt on
    assert push_env["SEIZU_EXPECTED_HEAD"] == _HEAD_SHA
    assert push_env["SEIZU_COMMIT_TITLE"] == "Bump requests from 2.31.0 to 2.32.4"
    assert push_env["SEIZU_HEAD_REPO"] == "seizu-bot/app"
    assert push_env["SEIZU_REPO"] == "org/app"
    assert result.status == "completed"
    assert result.pushed is True
    assert result.pr_url == "https://github.com/org/app/pull/42"


async def test_conflict_fix_without_conflicts_skips_the_agent() -> None:
    agent = _FakeBackend(outputs={"setup": f"SEIZU_BASE_SHA={_BASE_SHA}\nSEIZU_NO_CONFLICTS\n"})
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    with _settings(), _patched_open([agent, push], []):
        result = await run_conflict_fix(**_CONFLICT_TARGET)

    assert [p for p, _ in agent.calls] == ["install", "setup", "extract"]
    assert [p for p, _ in push.calls] == ["push_install", "push"]
    assert result.status == "completed"


async def test_conflict_fix_prompt_carries_the_conflict_footer() -> None:
    agent = _FakeBackend(outputs={"setup": _CONFLICTED_SETUP})
    with _settings(), _patched_open([agent, _FakeBackend()], []):
        await run_conflict_fix(**_CONFLICT_TARGET)

    prompt = " ".join(agent.files[sandbox_agent.PROMPT_PATH].split())
    assert "Security boundary" in prompt
    assert "git merge --squash" in prompt
    assert "Leave no conflict markers" in prompt
    assert "do NOT push" in prompt
    assert sandbox_remediation.PR_BODY_PATH not in prompt
    assert sandbox_remediation.PR_BODY_PATH not in agent.files


@pytest.mark.parametrize(
    ("phase", "output", "message"),
    [
        ("setup", "SEIZU_HEAD_MOVED\n", "moved after it was observed"),
        ("setup", "SEIZU_NO_MERGE_BASE\n", "shares no history"),
        ("setup", f"SEIZU_BASE_SHA={_BASE_SHA}\nSEIZU_NO_CHANGES\n", "already on the base branch"),
        ("extract", "SEIZU_UNRESOLVED_CONFLICTS\n", "left merge conflicts unresolved"),
    ],
)
async def test_conflict_fix_reports_why_it_stopped(phase: str, output: str, message: str) -> None:
    outputs = {"setup": _CONFLICTED_SETUP, phase: output}
    agent = _FakeBackend(outputs=outputs, fail_phase=phase)
    opens: list[dict[str, Any]] = []
    with _settings(), _patched_open([agent], opens):
        result = await run_conflict_fix(**_CONFLICT_TARGET)

    assert len(opens) == 1  # nothing was pushed
    assert result.status == "failed"
    assert message in (result.error or "")
    assert (result.error or "").startswith(f"{phase} phase:")


async def test_conflict_fix_ignores_markers_quoted_by_the_agent() -> None:
    agent = _FakeBackend(outputs={"setup": _CONFLICTED_SETUP, "agent": "echo SEIZU_HEAD_MOVED\n"})
    push = _FakeBackend(fail_phase="push")
    with _settings(), _patched_open([agent, push], []):
        result = await run_conflict_fix(**_CONFLICT_TARGET)

    assert result.status == "failed"
    assert "moved" not in (result.error or "")
    assert (result.error or "").startswith("push phase:")


async def test_conflict_fix_needs_the_base_commit_from_setup() -> None:
    agent = _FakeBackend(outputs={"setup": "Conflicting files:\nuv.lock\n"})
    with _settings(), _patched_open([agent], []):
        result = await run_conflict_fix(**_CONFLICT_TARGET)
    assert result.status == "failed"
    assert "no base commit" in (result.error or "")
    assert [p for p, _ in agent.calls] == ["install", "setup"]


@pytest.mark.parametrize("head_sha", ["", "abc", "A" * 40, "a" * 39 + ";"])
async def test_conflict_fix_refuses_an_invalid_head_before_any_sandbox(head_sha: str) -> None:
    backend = _FakeBackend()
    with _settings(), _patched_backend(backend):
        result = await run_conflict_fix(**{**_CONFLICT_TARGET, "expected_head_sha": head_sha})
    assert result.status == "failed"
    assert backend.calls == []


async def test_conflict_fix_never_ensures_a_fork() -> None:
    ensure = AsyncMock(return_value="seizu-bot/other")
    agent = _FakeBackend(outputs={"setup": _CONFLICTED_SETUP})
    push = _FakeBackend()
    with _settings(REMEDIATION_USE_FORK=True), _patched_fork(ensure), _patched_open([agent, push], []):
        await run_conflict_fix(**_CONFLICT_TARGET)
    ensure.assert_not_called()
    assert dict(push.calls)["push"]["SEIZU_HEAD_REPO"] == "seizu-bot/app"


def test_conflict_setup_rebuilds_the_change_on_the_base_without_pushing() -> None:
    setup = sandbox_remediation._CONFLICT_SETUP_SCRIPT
    assert '--branch "$SEIZU_BASE_BRANCH"' in setup
    assert '"$SEIZU_EXPECTED_HEAD"' in setup  # the observed head is checked first
    assert "git merge --squash" in setup
    assert "SEIZU_BASE_SHA=" in setup
    assert "git push" not in setup
    assert "github.com" not in setup


def test_conflict_extract_has_no_token_and_rejects_conflict_markers() -> None:
    extract = sandbox_remediation._CONFLICT_EXTRACT_SCRIPT
    assert "$GH_TOKEN" not in extract
    assert "--diff-filter=U" in extract
    assert "<<<<<<<" in extract
    assert "origin/$SEIZU_BASE_BRANCH..HEAD" in extract


def test_conflict_push_replaces_the_branch_only_at_the_observed_head() -> None:
    push = sandbox_remediation._CONFLICT_PUSH_SCRIPT
    assert 'LEASE="refs/heads/$SEIZU_BRANCH:$SEIZU_EXPECTED_HEAD"' in push
    assert push.count('--force-with-lease="$LEASE"') == 2  # the full-history retry is leased too
    assert 'git checkout -q -b "$SEIZU_BRANCH" "$SEIZU_BASE_SHA"' in push
    assert "git apply" in push
    assert "gh pr create" not in push
    assert "$GH_TOKEN" not in push


async def test_a_phase_scripts_exit_does_not_reach_the_login_shell(tmp_path):
    """A failing ~/.bash_logout must not replace a phase script's exit status.

    Bash runs it when a login shell executes the ``exit`` builtin, as a sandbox
    command's shell is; the agent image's logout fails without a terminal.
    """
    import asyncio
    import os

    (tmp_path / ".bash_logout").write_text("false\n")
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}

    async def status(command: str) -> int:
        proc = await asyncio.create_subprocess_exec(
            "bash", "-l", "-c", command, env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
        return await proc.wait()

    succeeding = "set -euo pipefail\necho Conflicting files:\nexit 0\n"
    assert await status(succeeding) == 1  # what the bare script did
    assert await status(sandbox_remediation.in_subshell(succeeding)) == 0
    assert await status(sandbox_remediation.in_subshell("exit 7")) == 7
    assert await status(sandbox_remediation.in_subshell("set -e\nfalse\necho unreachable")) == 1


async def test_the_agent_start_hook_runs_just_before_the_agent_with_the_rebuilt_on_base() -> None:
    agent = _FakeBackend(outputs={"setup": _CONFLICTED_SETUP})
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    seen: list[tuple[str, list[str]]] = []

    async def hook(base_sha: str) -> None:
        seen.append((base_sha, [phase for phase, _ in agent.calls]))

    with _settings(), _patched_open([agent, push], []):
        result = await run_conflict_fix(**_CONFLICT_TARGET, on_agent_start=hook)

    assert seen == [(_BASE_SHA, ["install", "setup"])]
    assert (result.agent_ran, result.base_sha) == (True, _BASE_SHA)


async def test_without_conflicts_the_hook_never_runs_and_the_result_says_so() -> None:
    agent = _FakeBackend(outputs={"setup": f"SEIZU_BASE_SHA={_BASE_SHA}\nSEIZU_NO_CONFLICTS\n"})
    push = _FakeBackend(outputs={"push": "SEIZU_PR_URL=https://github.com/org/app/pull/42\n"})
    hook = AsyncMock()
    with _settings(), _patched_open([agent, push], []):
        result = await run_conflict_fix(**_CONFLICT_TARGET, on_agent_start=hook)

    hook.assert_not_awaited()
    assert (result.status, result.agent_ran, result.base_sha) == ("completed", False, _BASE_SHA)


async def test_a_run_that_fails_before_the_agent_reports_it_never_ran() -> None:
    agent = _FakeBackend(fail_phase="setup")
    hook = AsyncMock()
    with _settings(), _patched_open([agent], []):
        result = await run_conflict_fix(**_CONFLICT_TARGET, on_agent_start=hook)

    hook.assert_not_awaited()
    assert (result.status, result.agent_ran) == ("failed", False)


async def test_a_failing_agent_start_hook_stops_the_run_before_the_agent() -> None:
    agent = _FakeBackend(outputs={"setup": _CONFLICTED_SETUP})
    with _settings(), _patched_open([agent], []):
        result = await run_conflict_fix(**_CONFLICT_TARGET, on_agent_start=AsyncMock(side_effect=RuntimeError("db")))

    assert [phase for phase, _ in agent.calls] == ["install", "setup"]
    assert result.status == "failed"
    assert (result.error or "").startswith("agent_start phase:")
    assert result.agent_ran is False


@pytest.mark.parametrize(
    ("head_repo", "expected_head"),
    [
        ("bot-forks/app", "bot-forks:seizu/dependency-update/pip-requests-2.32.4"),
        ("org/app", "seizu/dependency-update/pip-requests-2.32.4"),
    ],
)
async def test_fix_pushes_look_the_pr_up_by_its_head_owner(tmp_path, head_repo: str, expected_head: str) -> None:
    """A bare branch name finds no PR whose head is on a fork, so a fork push named the PR's owner."""
    import asyncio
    import os

    for script in (sandbox_remediation._FIX_PUSH_SCRIPT, sandbox_remediation._CONFLICT_PUSH_SCRIPT):
        assert sandbox_remediation._PR_LOOKUP in script
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\necho "https://github.com/org/app/pull/for/$3"\n')  # gh pr view <head> ...
    gh.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "SEIZU_REPO": "org/app",
        "SEIZU_HEAD_REPO": head_repo,
        "SEIZU_BRANCH": "seizu/dependency-update/pip-requests-2.32.4",
    }
    proc = await asyncio.create_subprocess_exec(
        "bash",
        "-c",
        f'set -euo pipefail\n{sandbox_remediation._PR_LOOKUP}echo "$PR_URL"',
        env=env,
        stdout=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()

    assert proc.returncode == 0
    assert out.decode().strip() == f"https://github.com/org/app/pull/for/{expected_head}"
