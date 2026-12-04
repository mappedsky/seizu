"""Manual smoke test for the CVE remediation two-sandbox flow.

Spins up **real** sandboxes -- E2B, or the coding agent's Bedrock AgentCore
runtime when the agent runs on bedrock -- using the configured ``SANDBOX_*`` /
``REMEDIATION_*`` settings and reproduces the credential-sensitive mechanics of the
``cve_dependency_remediation`` workflow end to end — **without** running a coding
agent or opening a pull request:

1. *Agent sandbox*: install gh, ``gh auth setup-git`` + clone, make a trivial
   commit **with no GitHub token in the environment** (standing in for the
   agent), then extract the change as a base64 git diff (also token-free).
2. *Push sandbox* (fresh, never ran step 1): install gh, clone fresh, apply the
   patch, and push the branch with the token. Then delete the test branch.

This is the check the mocked unit tests can't provide: that two real sandboxes,
gh, git, and the base64 patch handoff actually work, and that the push happens
from a separate sandbox than the one that made the commit. It reuses the real
install scripts and paths so it stays faithful as the code evolves.

    make remediation_smoke SMOKE_REPO=org/repo

Requires ``REMEDIATION_GITHUB_TOKEN`` (and ``SANDBOX_API_KEY`` on E2B, or the
``SANDBOX_AGENT_BEDROCK_*`` runtime on bedrock) configured, plus ``SMOKE_REPO``
naming a repo the token can push to. Exits 0 on a successful push.

``SMOKE_MODEL=1`` instead runs the configured coding-agent CLI, with exactly the
env a run gives it, on a one-line prompt: the check that its model credentials
work from inside the sandbox -- a provider key, a minted key, or, with
``SANDBOX_AGENT_MODEL_PROVIDER=bedrock`` and no key, the runtime role's
credentials from the VM's metadata service (SBX-022).

Fork mode (``REMEDIATION_USE_FORK=true``, or ``SMOKE_FORK=1`` to force it for
one run) exercises the fork path instead: the worker ensures the bot fork via
the real ``github_checks.ensure_fork`` (creation, readiness poll,
``REMEDIATION_FORK_ORG``), and the push sandbox syncs the fork's base branch
(merge-upstream) and pushes/deletes the branch on the **fork** — ``SMOKE_REPO``
then only needs read/fork access, not push. PR creation is not exercised in
either mode (the smoke test never opens PRs on the target repo).
"""

import asyncio
import os
import sys
import uuid
from contextlib import AbstractAsyncContextManager

# Work both as a module (python -m scripts.remediation_smoke) and as a plain
# script (python scripts/remediation_smoke.py): the workspace package is not
# pip-installed in the dev image, so put the project root on the path.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reporting import settings  # noqa: E402
from reporting.services import (
    github_checks,  # noqa: E402
    sandbox_agent,  # noqa: E402
)
from reporting.services import sandbox_remediation as sr  # noqa: E402
from reporting.services.sandbox_backend import SandboxBackend, open_backend  # noqa: E402

# Agent sandbox: gh only (the real agent CLI is irrelevant to this plumbing test).
_INSTALL = sr._agent_install_script("true")

# Clone the default branch (no --branch, so any repo works) and create the work
# branch. Mirrors the real setup phase's gh-based auth and tokenless clone URL.
_SETUP = f"""\
set -euo pipefail
export GIT_TERMINAL_PROMPT=0
git config --global user.name "$SEIZU_GIT_USER"
git config --global user.email "$SEIZU_GIT_EMAIL"
gh auth setup-git --hostname "$SEIZU_GITHUB_HOST"
git clone --depth 5 "https://$SEIZU_GITHUB_HOST/$SEIZU_REPO.git" {sr.REPO_PATH}
cd {sr.REPO_PATH}
git checkout -b "$SEIZU_BRANCH"
"""

# Stand-in for the agent phase: make a commit with NO token in the environment
# (proves local changes need no credentials, as the real agent phase relies on).
_AGENT = f"""\
set -euo pipefail
cd {sr.REPO_PATH}
printf 'seizu remediation smoke test: %s\\n' "$SEIZU_BRANCH" >> SEIZU_SMOKE_TEST.md
git add SEIZU_SMOKE_TEST.md
git commit -q -m "seizu smoke: add marker file"
echo SEIZU_SMOKE_AGENT_OK
"""

# Extract the change as a base64 git diff (token-free), for the push sandbox.
_EXTRACT = f"""\
set -euo pipefail
cd {sr.REPO_PATH}
git diff --binary "origin/HEAD..HEAD" | base64 -w0 > {sr.CHANGES_B64_PATH}
echo SEIZU_SMOKE_EXTRACT_OK
"""

# Push sandbox: fresh clone, apply the patch (never ran the "agent"), push.
# Mirrors _PUSH_SCRIPT's fork conditional: with SEIZU_FORK_REPO set, sync the
# fork's base branch (so the shallow push finds its ancestor objects) and push
# to the fork instead of the target repo. The smoke setup clones the default
# branch (no --branch), so the base branch name is read from origin/HEAD.
_PUSH = f"""\
set -euo pipefail
export GIT_TERMINAL_PROMPT=0
git config --global user.name "$SEIZU_GIT_USER"
git config --global user.email "$SEIZU_GIT_EMAIL"
gh auth setup-git --hostname "$SEIZU_GITHUB_HOST"
git clone --depth 5 "https://$SEIZU_GITHUB_HOST/$SEIZU_REPO.git" {sr.REPO_PATH}
cd {sr.REPO_PATH}
git checkout -b "$SEIZU_BRANCH"
base64 -d {sr.CHANGES_B64_PATH} | git apply --index --whitespace=nowarn
git commit -q -m "seizu remediation smoke test"
if [ -n "${{SEIZU_FORK_REPO:-}}" ]; then
  BASE_BRANCH="$(git rev-parse --abbrev-ref origin/HEAD | cut -d/ -f2-)"
  gh api --method POST "repos/$SEIZU_FORK_REPO/merge-upstream" -f "branch=$BASE_BRANCH" >/dev/null 2>&1 \\
    || echo "fork base-branch sync failed; pushing anyway"
  git remote add fork "https://$SEIZU_GITHUB_HOST/$SEIZU_FORK_REPO.git"
  git push --force -u fork "$SEIZU_BRANCH"
else
  git push --force -u origin "$SEIZU_BRANCH"
fi
echo SEIZU_SMOKE_PUSH_OK
"""

_CLEANUP = f"""\
set -euo pipefail
export GIT_TERMINAL_PROMPT=0
cd {sr.REPO_PATH}
if [ -n "${{SEIZU_FORK_REPO:-}}" ]; then
  git push fork --delete "$SEIZU_BRANCH" || true
else
  git push origin --delete "$SEIZU_BRANCH" || true
fi
echo SEIZU_SMOKE_CLEANUP_DONE
"""


def _fail(message: str) -> int:
    print(f"SMOKE FAILED: {message}", file=sys.stderr)
    return 2


def _sandbox_config_error() -> str | None:
    """Why the agent's sandbox provider cannot open sandboxes, or None."""
    if sandbox_agent.sandbox_provider() == "bedrock":
        errors = settings.sandbox_agent_bedrock_configuration_errors()
        return "; ".join(errors) if errors else None
    return None if settings.SANDBOX_API_KEY else "SANDBOX_API_KEY is not configured"


def _open_agent_sandbox(*, timeout_seconds: int, template: str | None) -> AbstractAsyncContextManager[SandboxBackend]:
    """Open a sandbox where a remediation run would: the agent's provider and runtime."""
    return open_backend(
        api_key=settings.SANDBOX_API_KEY,
        domain=settings.SANDBOX_DOMAIN,
        sandbox_provider=sandbox_agent.sandbox_provider(),
        bedrock_runtime="agent",
        allow_internet=True,
        timeout_seconds=timeout_seconds,
        template=template,
    )


async def _run() -> int:
    repo = os.environ.get("SMOKE_REPO", "").strip()
    if not repo:
        return _fail("set SMOKE_REPO=org/repo (a repo the token can push to)")
    if (missing := _sandbox_config_error()) is not None:
        return _fail(missing)
    if not settings.REMEDIATION_GITHUB_TOKEN:
        return _fail("REMEDIATION_GITHUB_TOKEN is not configured")
    if (invalid := sr.validate_target(repo, "placeholder", "placeholder")) is not None:
        return _fail(invalid)

    token = settings.REMEDIATION_GITHUB_TOKEN
    host = settings.REMEDIATION_GITHUB_HOST
    branch = f"seizu/dependency-update/smoke-{uuid.uuid4().hex[:8]}"
    provider = sandbox_agent.resolve_provider()
    template = sandbox_agent.resolve_template(provider) if provider is not None else None

    def mask(text: str) -> str:
        return text.replace(token, "***") if token else text

    def on_output(chunk: str) -> None:
        sys.stdout.write(mask(chunk))
        sys.stdout.flush()

    gh_env = {"GH_TOKEN": token, "GH_ENTERPRISE_TOKEN": token, "GH_HOST": host}
    target_env = {"SEIZU_GITHUB_HOST": host, "SEIZU_REPO": repo, "SEIZU_BRANCH": branch}

    # Fork mode (the configured setting, or SMOKE_FORK=1 to force it for one
    # run): ensure the bot fork exactly as the real flow does, worker-side, and
    # hand the push script the fork name so it pushes there instead.
    fork_repo = ""
    if settings.REMEDIATION_USE_FORK or os.environ.get("SMOKE_FORK"):
        print(f"Fork mode: ensuring fork of {repo} (org={settings.REMEDIATION_FORK_ORG or '(token user)'})")
        try:
            fork_repo = await github_checks.ensure_fork(repo, org=settings.REMEDIATION_FORK_ORG)
        except Exception as exc:  # noqa: BLE001
            return _fail(f"ensure_fork failed: {mask(str(exc))[:800]}")
        if not sr._REPO_FULLNAME_RE.match(fork_repo):
            return _fail(f"ensure_fork returned an invalid repo name: {fork_repo!r}")
        target_env["SEIZU_FORK_REPO"] = fork_repo

    git_id_env = {"SEIZU_GIT_USER": settings.REMEDIATION_GIT_USER, "SEIZU_GIT_EMAIL": settings.REMEDIATION_GIT_EMAIL}
    token_env = {**gh_env, **git_id_env, **target_env}
    # gh install reads the pinned version from env (no secret); required by set -u.
    gh_install_env = {"SEIZU_GH_VERSION": settings.REMEDIATION_GH_VERSION}

    async def run(backend: SandboxBackend, name: str, script: str, envs: dict[str, str]) -> str:
        print(f"\n===== {name} =====")
        return await backend.run_bash_streaming(script, timeout_seconds=300, on_output=on_output, envs=envs)

    print(
        f"Smoke test: repo={repo} host={host} branch={branch} "
        f"template={template or '(base image)'} push_target={fork_repo or repo}"
    )

    # --- Agent sandbox: clone, "agent" commit (no token), extract patch --------
    print("\n########## AGENT SANDBOX ##########")
    async with _open_agent_sandbox(timeout_seconds=420, template=template) as agent:
        try:
            await run(agent, "install", _INSTALL, gh_install_env)
            await run(agent, "setup", _SETUP, token_env)
            # No token here — mirrors the real agent phase.
            await run(agent, "agent (no token)", _AGENT, {"SEIZU_BRANCH": branch})
            await run(agent, "extract (no token)", _EXTRACT, {})
            patch_b64 = await agent.read_file(sr.CHANGES_B64_PATH)
        except Exception as exc:  # noqa: BLE001
            print(f"\nagent sandbox failed: {mask(str(exc))[:800]}", file=sys.stderr)
            return _fail("agent sandbox / extract failed — see output above")

    if not patch_b64.strip():
        return _fail("extract produced an empty patch")

    # --- Push sandbox (fresh): apply patch + push, then delete the branch ------
    print("\n########## PUSH SANDBOX (fresh) ##########")
    pushed = False
    async with _open_agent_sandbox(timeout_seconds=420, template=None) as push:
        try:
            await push.write_file(sr.CHANGES_B64_PATH, patch_b64)
            await run(push, "push_install", sr._PUSH_INSTALL, gh_install_env)
            out = await run(push, "push", _PUSH, token_env)
            pushed = "SEIZU_SMOKE_PUSH_OK" in out
        except Exception as exc:  # noqa: BLE001
            print(f"\npush sandbox failed: {mask(str(exc))[:800]}", file=sys.stderr)
        finally:
            print("\n===== cleanup =====")
            try:
                await run(push, "cleanup", _CLEANUP, {**gh_env, **target_env})
            except Exception as exc:  # noqa: BLE001
                print(f"cleanup best-effort failed: {mask(str(exc))}", file=sys.stderr)

    if pushed:
        where = f"pushed to the fork {fork_repo}" if fork_repo else "pushed"
        print(f"\nSMOKE PASS — patch handed from the agent sandbox to a fresh push sandbox and {where}")
        return 0
    return _fail("push did not succeed — see output above")


async def _run_proxy() -> int:
    """Probe the credential-proxy path: boot a private LiteLLM proxy in its own
    sandbox, mint a virtual key, and confirm a *second* sandbox can reach it via
    the E2B traffic-access header — the fragile, otherwise-unverified plumbing.
    Does not run a real coding agent. Needs SANDBOX_AGENT_* configured with a real
    provider key (and SANDBOX_AGENT_MODEL for opencode)."""
    if sandbox_agent.sandbox_provider() != "e2b":
        return _fail("the credential proxy runs on E2B only")
    if not settings.SANDBOX_API_KEY:
        return _fail("SANDBOX_API_KEY is not configured")
    provider = sandbox_agent.resolve_provider()
    if provider is None:
        return _fail("SANDBOX_AGENT_PROVIDER is unknown (expected claude, codex, or opencode)")
    if sandbox_agent.proxy_namespace(provider) is None:
        return _fail("no proxy namespace — set SANDBOX_AGENT_MODEL (required for opencode)")
    # The lock is the point of this probe when there is no template: it is what
    # the proxy sandbox installs, and an unusable one should fail here.
    if (
        not settings.SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE
        and (invalid := sandbox_agent.proxy_lock_error()) is not None
    ):
        return _fail(invalid)
    # Pass ONLY literal strings to _fail(): resolve_*() returns the fallback API
    # key in the same tuple as its error, so surfacing that error to a print/log
    # trips CodeQL's clear-text-logging (and risks leaking on real imprecision).
    # ``fallback``/``real_key`` are secrets — used for masking + the proxy, never printed.
    _key_envs, fallback, _err = sandbox_agent.resolve_key_envs_and_fallback(provider)
    real_key = settings.SANDBOX_AGENT_API_KEY or fallback
    if not real_key:
        return _fail("no real provider key (SANDBOX_AGENT_API_KEY or the global provider key)")

    mask_secrets: list[str] = [real_key]

    def mask(text: str) -> str:
        for secret in mask_secrets:
            text = text.replace(secret, "***") if secret else text
        return text

    def on_output(chunk: str) -> None:
        sys.stdout.write(mask(chunk))
        sys.stdout.flush()

    async def run_phase(
        backend: SandboxBackend, name: str, script: str, envs: dict[str, str], timeout_seconds: int | None = None
    ) -> str:
        print(f"\n===== {name} =====")
        return await backend.run_bash_streaming(
            script, timeout_seconds=timeout_seconds or 300, on_output=on_output, envs=envs
        )

    # Say which setup is under test. With a template nothing is installed and
    # nothing inspects the image, so this line is the only record of what was
    # actually exercised — a template that never reached the process, or a lock
    # swapped underneath, would otherwise look exactly like a pass.
    template = settings.SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE
    if template:
        install = f"none — template {template} used as built (contents not inspected)"
    else:
        lock = sandbox_agent.read_proxy_lock()
        install = (
            f"{lock.path} ({' '.join(lock.requirements)}, python {lock.python}/{lock.machine})"
            if lock
            else "(no usable lock)"
        )
    print(f"Proxy smoke: provider={provider.name} namespace={sandbox_agent.proxy_namespace(provider)}")
    print(f"             install: {install}")
    print("\n########## PROXY SANDBOX (private LiteLLM) ##########")
    reachable = False
    async with sandbox_agent.credential_proxy(
        provider=provider,
        real_key=real_key,
        budget="1",
        # Must outlast the install phase's own bound (installing LiteLLM's proxy
        # tree from PyPI on a base image is the long pole), or E2B reaps the
        # sandbox mid-install and the failure looks like a proxy bug.
        sandbox_timeout_seconds=sandbox_agent._PROXY_INSTALL_TIMEOUT_SECONDS + 300,
        run_phase=run_phase,
        mask_secrets=mask_secrets,
    ) as (base_url, _agent_key, access_token):
        suffix = provider.proxy_base_suffix
        root = base_url[: -len(suffix)] if suffix and base_url.endswith(suffix) else base_url
        print(f"\nproxy up: base_url={base_url} private={bool(access_token)}")
        print("\n########## SECOND SANDBOX (reaches the private proxy) ##########")
        async with open_backend(
            api_key=settings.SANDBOX_API_KEY,
            domain=settings.SANDBOX_DOMAIN,
            allow_internet=True,
            timeout_seconds=180,
        ) as agent:
            hdr = f'-H "e2b-traffic-access-token: {access_token}"' if access_token else ""
            check = f'curl -fsS {hdr} "{root}/health/liveliness" && printf "\\nSEIZU_PROXY_REACHABLE\\n"'
            out = await run_phase(agent, "reachability", check, {}, timeout_seconds=120)
            reachable = "SEIZU_PROXY_REACHABLE" in out

    if reachable:
        print("\nSMOKE PASS — private proxy booted and is reachable from a second sandbox via the traffic header")
        return 0
    return _fail("the second sandbox could not reach the private proxy — see output above")


_MODEL_MARKER = "SEIZU_MODEL_OK"


async def _run_model() -> int:
    """Run the agent CLI once, with a run's real env, and check the model answered.

    Exercises the model credentials from inside the sandbox -- the one part of a
    run the git smoke test does not reach. Spends a few tokens.
    """
    if (error := sandbox_agent.agent_config_error()) is not None:
        return _fail(error)
    if sandbox_agent.use_credential_proxy(sandbox_agent.PROVIDERS[settings.SANDBOX_AGENT_PROVIDER]):
        return _fail("the credential proxy is probed with SMOKE_PROXY=1")
    provider = sandbox_agent.PROVIDERS[settings.SANDBOX_AGENT_PROVIDER]
    key_envs, fallback, _err = sandbox_agent.resolve_key_envs_and_fallback(provider)
    try:
        key = await sandbox_agent.mint_agent_api_key(fallback)
    except Exception as exc:  # noqa: BLE001
        return _fail(f"agent API key unavailable: {type(exc).__name__}")
    env = sandbox_agent.build_agent_env(provider, key_envs, key, settings.SANDBOX_AGENT_BASE_URL or None)

    def mask(text: str) -> str:
        return text.replace(key, "***") if key else text

    def on_output(chunk: str) -> None:
        sys.stdout.write(mask(chunk))
        sys.stdout.flush()

    credentials = "a Bedrock API key" if key and sandbox_agent.uses_bedrock_models() else "a provider key"
    if not key:
        credentials = "the sandbox's own AWS credentials (the runtime role)"
    print(
        f"Model smoke: cli={provider.name} sandbox={sandbox_agent.sandbox_provider()} "
        f"models={'bedrock' if sandbox_agent.uses_bedrock_models() else 'direct'} credentials={credentials}"
    )
    workdir = "/home/user/model-smoke"
    template = sandbox_agent.resolve_template(provider)
    async with _open_agent_sandbox(timeout_seconds=600, template=template) as sandbox:
        try:
            print("\n===== install =====")
            await sandbox.run_bash_streaming(
                f"set -euo pipefail\n{provider.install_cmd}\nmkdir -p {workdir} && cd {workdir} && git init -q",
                timeout_seconds=300,
                on_output=on_output,
            )
            await sandbox.write_file(
                sandbox_agent.PROMPT_PATH, f"Reply with exactly this word and nothing else: {_MODEL_MARKER}"
            )
            for path, content in sandbox_agent.agent_files(provider).items():
                await sandbox.write_file(path, content)
            print("\n===== agent =====")
            out = await sandbox.run_bash_streaming(
                sandbox_agent.agent_run_script(provider, workdir), timeout_seconds=300, on_output=on_output, envs=env
            )
        except Exception as exc:  # noqa: BLE001
            print(f"\nagent run failed: {mask(str(exc))[:800]}", file=sys.stderr)
            return _fail("the agent CLI did not run — see output above")
    if _MODEL_MARKER in out:
        print(f"\nSMOKE PASS — the agent reached its model with {credentials}")
        return 0
    return _fail("the agent ran but never answered with the marker — see output above")


def main() -> None:
    # SMOKE_PROXY=1 probes the credential proxy, SMOKE_MODEL=1 the agent's model
    # credentials; otherwise the two-sandbox git flow.
    if os.environ.get("SMOKE_PROXY"):
        runner = _run_proxy
    elif os.environ.get("SMOKE_MODEL"):
        runner = _run_model
    else:
        runner = _run
    raise SystemExit(asyncio.run(runner()))


if __name__ == "__main__":
    main()
