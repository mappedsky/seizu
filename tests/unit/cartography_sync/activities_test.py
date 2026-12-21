import stat

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from cartography_sync.activities import run_cartography_module
from cartography_sync.shared import CartographyModuleActivityInput


def _write_stub(tmp_path, body: str) -> str:
    """Write an executable stand-in for the cartography CLI."""
    path = tmp_path / "cartography-stub"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.fixture
def sync_env(monkeypatch, tmp_path):
    """Point the activity at a stub binary and a fixed Neo4j URI."""
    monkeypatch.setenv("CARTOGRAPHY_NEO4J_URI", "bolt://neo4j:7687")
    monkeypatch.delenv("CARTOGRAPHY_NEO4J_USER", raising=False)
    monkeypatch.delenv("CARTOGRAPHY_ENABLED_MODULES", raising=False)

    def _use(body: str) -> None:
        monkeypatch.setenv("CARTOGRAPHY_BIN", _write_stub(tmp_path, body))

    return _use


async def test_successful_run_returns_result_with_output_tail(sync_env):
    sync_env('echo "syncing all the things"')
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="cve", params={})
    )
    assert result.status == "completed"
    assert result.exit_code == 0
    assert "syncing all the things" in result.output_tail
    assert result.duration_seconds >= 0


async def test_argv_reaches_subprocess_as_single_tokens(sync_env):
    sync_env('for arg in "$@"; do echo "TOKEN:$arg"; done')
    result = await ActivityEnvironment().run(
        run_cartography_module,
        CartographyModuleActivityInput(module="aws", params={"aws_requested_syncs": "ec2,s3"}),
    )
    assert "TOKEN:--neo4j-uri=bolt://neo4j:7687" in result.output_tail
    assert "TOKEN:--selected-modules=aws" in result.output_tail
    assert "TOKEN:--aws-requested-syncs=ec2,s3" in result.output_tail


async def test_nonzero_exit_raises_retryable_module_failure(sync_env):
    sync_env('echo "boom"; exit 3')
    with pytest.raises(ApplicationError) as excinfo:
        await ActivityEnvironment().run(run_cartography_module, CartographyModuleActivityInput(module="cve", params={}))
    assert excinfo.value.type == "CartographyModuleFailed"
    assert not excinfo.value.non_retryable
    assert "exited 3" in str(excinfo.value)
    assert "boom" in str(excinfo.value)


async def test_invalid_params_raise_non_retryable_config_error(sync_env):
    sync_env("echo never-runs")
    with pytest.raises(ApplicationError) as excinfo:
        await ActivityEnvironment().run(
            run_cartography_module,
            CartographyModuleActivityInput(module="cve", params={"neo4j_uri": "bolt://evil"}),
        )
    assert excinfo.value.type == "CartographyConfigError"
    assert excinfo.value.non_retryable


async def test_missing_required_env_raises_config_error(sync_env, monkeypatch):
    sync_env("echo never-runs")
    monkeypatch.delenv("CARTOGRAPHY_GITHUB_CONFIG", raising=False)
    monkeypatch.delenv("CARTOGRAPHY_GITHUB_TOKEN", raising=False)
    with pytest.raises(ApplicationError) as excinfo:
        await ActivityEnvironment().run(
            run_cartography_module, CartographyModuleActivityInput(module="github", params={})
        )
    assert excinfo.value.type == "CartographyConfigError"
    assert "CARTOGRAPHY_GITHUB_CONFIG" in str(excinfo.value)


async def test_missing_neo4j_uri_raises_config_error(sync_env, monkeypatch):
    sync_env("echo never-runs")
    monkeypatch.delenv("CARTOGRAPHY_NEO4J_URI")
    with pytest.raises(ApplicationError) as excinfo:
        await ActivityEnvironment().run(run_cartography_module, CartographyModuleActivityInput(module="cve", params={}))
    assert excinfo.value.type == "CartographyConfigError"


async def test_subprocess_env_is_scrubbed(sync_env, monkeypatch):
    sync_env("env | cut -d= -f1")
    monkeypatch.setenv("CARTOGRAPHY_GITHUB_CONFIG", "gh-config")
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-leak")
    monkeypatch.setenv("REMEDIATION_GITHUB_TOKEN", "must-not-leak")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="github", params={})
    )
    names = set(result.output_tail.split())
    assert "CARTOGRAPHY_GITHUB_CONFIG" in names
    assert "PATH" in names
    assert "REMEDIATION_GITHUB_TOKEN" not in names
    assert "ANTHROPIC_API_KEY" not in names
    assert "GITHUB_TOKEN" not in names
    # The activity's own config vars don't leak into the subprocess either.
    assert "CARTOGRAPHY_NEO4J_URI" not in names


async def test_alternate_authentication_swaps_the_declared_credentials(sync_env, monkeypatch):
    sync_env("env | cut -d= -f1")
    monkeypatch.setenv("CARTOGRAPHY_OKTA_PRIVATE_KEY", "pem")
    monkeypatch.setenv("CARTOGRAPHY_OKTA_API_KEY", "api-key")
    result = await ActivityEnvironment().run(
        run_cartography_module,
        CartographyModuleActivityInput(module="okta", params={"okta_org_id": "acme", "okta_client_id": "0oa1"}),
    )
    names = set(result.output_tail.split())
    assert "CARTOGRAPHY_OKTA_PRIVATE_KEY" in names
    # The replaced API key never reaches the subprocess.
    assert "CARTOGRAPHY_OKTA_API_KEY" not in names


async def test_alternate_authentication_requires_its_own_credential(sync_env, monkeypatch):
    sync_env("echo never-runs")
    monkeypatch.delenv("CARTOGRAPHY_OKTA_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("CARTOGRAPHY_OKTA_API_KEY", "api-key")
    with pytest.raises(ApplicationError) as excinfo:
        await ActivityEnvironment().run(
            run_cartography_module,
            CartographyModuleActivityInput(module="okta", params={"okta_org_id": "acme", "okta_client_id": "0oa1"}),
        )
    assert excinfo.value.type == "CartographyConfigError"
    assert "CARTOGRAPHY_OKTA_PRIVATE_KEY" in str(excinfo.value)


async def test_gke_reads_translated_google_credentials(sync_env, monkeypatch):
    sync_env("env | cut -d= -f1")
    monkeypatch.setenv("CARTOGRAPHY_GOOGLE_APPLICATION_CREDENTIALS", "/etc/cartography/gcp-credentials.json")
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="kubernetes", params={})
    )
    assert "GOOGLE_APPLICATION_CREDENTIALS" in set(result.output_tail.split())


async def test_sdk_env_is_translated_from_prefixed_worker_name(sync_env, monkeypatch):
    sync_env("env | cut -d= -f1")
    monkeypatch.setenv("CARTOGRAPHY_AWS_PROFILE", "audit")
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="aws", params={})
    )
    names = set(result.output_tail.split())
    assert "AWS_PROFILE" in names
    assert "CARTOGRAPHY_AWS_PROFILE" not in names


async def test_deprecated_github_token_alias_becomes_prefixed_config(sync_env, monkeypatch, caplog):
    sync_env("env | cut -d= -f1")
    monkeypatch.delenv("CARTOGRAPHY_GITHUB_CONFIG", raising=False)
    monkeypatch.setenv("CARTOGRAPHY_GITHUB_TOKEN", "legacy-base64-config")
    with caplog.at_level("WARNING", logger="cartography_sync.activities"):
        result = await ActivityEnvironment().run(
            run_cartography_module, CartographyModuleActivityInput(module="github", params={})
        )
    names = set(result.output_tail.split())
    assert "CARTOGRAPHY_GITHUB_CONFIG" in names
    assert "CARTOGRAPHY_GITHUB_TOKEN" not in names
    assert "CARTOGRAPHY_GITHUB_TOKEN is deprecated" in caplog.text


async def test_preferred_github_config_wins_over_deprecated_alias(sync_env, monkeypatch):
    sync_env('printf "%s" "$CARTOGRAPHY_GITHUB_CONFIG"')
    monkeypatch.setenv("CARTOGRAPHY_GITHUB_CONFIG", "preferred-config")
    monkeypatch.setenv("CARTOGRAPHY_GITHUB_TOKEN", "legacy-config")
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="github", params={})
    )
    assert result.output_tail == "preferred-config"


async def test_neo4j_auth_flags_added_without_password_in_argv(sync_env, monkeypatch):
    sync_env('for arg in "$@"; do echo "TOKEN:$arg"; done; env | cut -d= -f1')
    monkeypatch.setenv("CARTOGRAPHY_NEO4J_USER", "neo4j")
    monkeypatch.setenv("CARTOGRAPHY_NEO4J_PASSWORD", "hunter2")
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="cve", params={})
    )
    assert "TOKEN:--neo4j-user=neo4j" in result.output_tail
    assert "TOKEN:--neo4j-password-env-var=NEO4J_PASSWORD" in result.output_tail
    assert "hunter2" not in result.output_tail  # value only in env, never argv
    assert "NEO4J_PASSWORD" in result.output_tail.split()


async def test_subprocess_output_is_mirrored_to_log_with_module_prefix(sync_env, caplog):
    sync_env('echo "line one"; echo "line two"')
    with caplog.at_level("INFO", logger="cartography_sync.activities"):
        await ActivityEnvironment().run(run_cartography_module, CartographyModuleActivityInput(module="cve", params={}))
    mirrored = [r.getMessage() for r in caplog.records if r.getMessage().startswith("cartography[cve]")]
    assert "cartography[cve] line one" in mirrored
    assert "cartography[cve] line two" in mirrored
    # Lifecycle messages carry the run context inline (the thin worker's
    # plain formatter drops `extra` fields).
    lifecycle = [r.getMessage() for r in caplog.records if "cartography sync" in r.getMessage().lower()]
    assert any("module=cve" in m and "workflow=" in m for m in lifecycle)


async def test_timeout_terminates_subprocess(sync_env):
    sync_env("sleep 30")
    with pytest.raises(ApplicationError) as excinfo:
        await ActivityEnvironment().run(
            run_cartography_module,
            CartographyModuleActivityInput(module="cve", params={}, timeout_seconds=1),
        )
    assert excinfo.value.type == "CartographyModuleFailed"
    assert "timed out" in str(excinfo.value)


async def test_worker_side_enabled_modules_allowlist(sync_env, monkeypatch):
    sync_env("echo ok")
    monkeypatch.setenv("CARTOGRAPHY_ENABLED_MODULES", "github")
    monkeypatch.setenv("CARTOGRAPHY_GITHUB_CONFIG", "gh-config")
    # Disabled module → non-retryable config error even though it's registered.
    with pytest.raises(ApplicationError) as excinfo:
        await ActivityEnvironment().run(run_cartography_module, CartographyModuleActivityInput(module="cve", params={}))
    assert excinfo.value.type == "CartographyConfigError"
    assert excinfo.value.non_retryable
    assert "CARTOGRAPHY_ENABLED_MODULES" in str(excinfo.value)
    # Enabled module runs; structural stages are always allowed.
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="github", params={})
    )
    assert result.status == "completed"
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="analysis", params={})
    )
    assert result.status == "completed"


async def test_worker_side_allowlist_uses_shared_whitespace_parsing(sync_env, monkeypatch):
    sync_env("echo ok")
    monkeypatch.setenv("CARTOGRAPHY_ENABLED_MODULES", " cve , github ")
    result = await ActivityEnvironment().run(
        run_cartography_module, CartographyModuleActivityInput(module="cve", params={})
    )
    assert result.status == "completed"
