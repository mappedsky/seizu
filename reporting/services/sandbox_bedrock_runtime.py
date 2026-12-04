"""Provision the Amazon Bedrock AgentCore runtimes that host sandboxes.

There are two, each a :class:`sandbox_bedrock.RuntimeSpec`: the chat sandbox's
(``SANDBOX_BEDROCK_*``) and the coding agent's (``SANDBOX_AGENT_BEDROCK_*``).
:func:`reconcile_runtime` makes one match its settings: it creates the runtime
when it is missing and updates it only when what is deployed differs from what
is configured. It runs in the Temporal worker at startup; web processes never
write, they only look a runtime up (:func:`sandbox_bedrock.resolve_runtime_arn`).

With ``<prefix>_MANAGE_RUNTIME=false`` an operator owns the runtime and Seizu
only reads it: :func:`check_operator_runtime` verifies that the version the
configured endpoint serves mounts the workspace Seizu deletes and reaps (or, for
the coding agent's, mounts none).

Every Create/Update carries a ``clientToken`` derived from the configuration it
applies and the version it replaces, so worker replicas starting together send
identical requests that AgentCore applies once (SBX-021).

An update creates a new runtime version, and with ``session`` storage a new
version starts every session with an empty workspace. That is why nothing is
updated unless a configured value actually changed, and why an update is logged
as a warning.
"""

import asyncio
import hashlib
import json
import logging
import time
from typing import Any

from reporting.services import sandbox_bedrock
from reporting.services.sandbox_bedrock import RuntimeSpec
from reporting.services.sandbox_protocol import WORKSPACE_MOUNT

logger = logging.getLogger(__name__)

#: How long to wait for the runtime to reach READY after a change.
_READY_TIMEOUT_SECONDS = 20 * 60
_POLL_SECONDS = 10.0

_PLATFORM_VERSION = "V2"


def _filesystem_configuration(spec: RuntimeSpec | None = None) -> dict[str, Any] | None:
    """The workspace mount ``spec`` (the chat sandbox's by default) needs, or ``None`` for none."""
    from reporting import settings

    spec = spec or sandbox_bedrock.sandbox_runtime()
    if spec.storage == "none":
        return None
    if spec.storage == "s3":
        mount: dict[str, Any] = {
            "bucket": settings.SANDBOX_BEDROCK_S3_BUCKET,
            "mountPath": WORKSPACE_MOUNT,
            # AgentCore substitutes the session id, giving each sandbox its own
            # prefix -- the same layout sandbox_bedrock lists and deletes.
            "prefix": f"{sandbox_bedrock.s3_prefix()}/{{runtimeSessionId}}/",
        }
        if settings.SANDBOX_BEDROCK_S3_BUCKET_OWNER:
            mount["s3BucketOwner"] = settings.SANDBOX_BEDROCK_S3_BUCKET_OWNER
        if settings.SANDBOX_BEDROCK_S3_BUCKET_REGION:
            mount["s3BucketRegion"] = settings.SANDBOX_BEDROCK_S3_BUCKET_REGION
        return {"s3BucketMount": mount}
    return {"sessionStorage": {"mountPath": WORKSPACE_MOUNT}}


def desired_configuration(spec: RuntimeSpec | None = None) -> dict[str, Any]:
    """The runtime fields Seizu manages, as Create/Update request parameters.

    A runtime with no storage carries no ``filesystemConfigurations`` at all;
    :func:`differences` notices one that has gained a mount.
    """
    spec = spec or sandbox_bedrock.sandbox_runtime()
    if spec.subnets:
        network: dict[str, Any] = {
            "networkMode": "VPC",
            "networkModeConfig": {"subnets": list(spec.subnets), "securityGroups": list(spec.security_groups)},
        }
    else:
        network = {"networkMode": "PUBLIC"}
    desired: dict[str, Any] = {
        "agentRuntimeArtifact": {"containerConfiguration": {"containerUri": spec.image}},
        "roleArn": spec.role_arn,
        "networkConfiguration": network,
        "protocolConfiguration": {"serverProtocol": "HTTP"},
        "lifecycleConfiguration": {
            "idleRuntimeSessionTimeout": spec.idle_timeout_seconds,
            "maxLifetime": spec.max_lifetime_seconds,
        },
        "platformVersion": _PLATFORM_VERSION,
    }
    if (mount := _filesystem_configuration(spec)) is not None:
        desired["filesystemConfigurations"] = [mount]
    return desired


def _matches(desired: Any, current: Any) -> bool:
    """Whether everything in ``desired`` is present, equal, in ``current``.

    Fields the service adds on its side (defaults, ids) are ignored; lists of
    plain values compare as sets, since the service may reorder subnets.
    """
    if isinstance(desired, dict):
        return isinstance(current, dict) and all(_matches(v, current.get(k)) for k, v in desired.items())
    if isinstance(desired, list):
        if not isinstance(current, list) or len(desired) != len(current):
            return False
        if all(not isinstance(item, (dict, list)) for item in desired):
            return sorted(map(str, desired)) == sorted(map(str, current))
        return all(_matches(d, c) for d, c in zip(desired, current, strict=True))
    return bool(desired == current)


def differences(desired: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Names of the managed fields whose deployed value differs from the configured one."""
    changed = [key for key, value in desired.items() if not _matches(value, current.get(key))]
    if "filesystemConfigurations" not in desired and current.get("filesystemConfigurations"):
        changed.append("filesystemConfigurations")
    if not (current.get("metadataConfiguration") or {}).get("requireMMDSV2"):
        changed.append("metadataConfiguration")
    return changed


def _client_token(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


async def _get(runtime_id: str) -> dict[str, Any]:
    client = sandbox_bedrock.control_client()
    return dict(await sandbox_bedrock.run_blocking(client.get_agent_runtime, agentRuntimeId=runtime_id))


async def _wait_ready(runtime_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
    while True:
        runtime = await _get(runtime_id)
        status = runtime.get("status", "")
        if status == "READY":
            return runtime
        if status.endswith("_FAILED"):
            raise RuntimeError(
                f"sandbox runtime {runtime.get('agentRuntimeName')!r} is {status}: {runtime.get('failureReason', '')}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(f"sandbox runtime {runtime.get('agentRuntimeName')!r} still {status}")
        await asyncio.sleep(_POLL_SECONDS)


async def _update(
    runtime: dict[str, Any], desired: dict[str, Any], changed: list[str], spec: RuntimeSpec
) -> dict[str, Any]:
    runtime_id = str(runtime["agentRuntimeId"])
    logger.warning(
        "Updating sandbox runtime %s (%s). This creates a new runtime version%s.",
        runtime.get("agentRuntimeName"),
        ", ".join(changed),
        "; with session storage every sandbox starts again with an empty workspace"
        if spec.storage == "session"
        else "",
    )
    client = sandbox_bedrock.control_client()
    await sandbox_bedrock.run_blocking(
        client.update_agent_runtime,
        agentRuntimeId=runtime_id,
        clientToken=_client_token("update", runtime_id, runtime.get("agentRuntimeVersion"), desired),
        metadataConfiguration={"requireMMDSV2": True},
        **desired,
    )
    return await _wait_ready(runtime_id)


def runtime_wanted(spec: RuntimeSpec) -> bool:
    """Whether this deployment runs sandboxes on ``spec``'s runtime at all.

    The chat sandbox's when the sandbox is enabled on the bedrock provider; the
    coding agent's when the agent runs on bedrock and its runtime is configured
    (:func:`sandbox_agent.bedrock_runtime_configured`), validly -- a deployment
    that only runs chat on bedrock must not be told about a runtime it never
    asked for, and an invalid configuration is reported, not sent to AWS.
    """
    from reporting import settings
    from reporting.services import sandbox_agent

    if spec.kind == "agent":
        return (
            sandbox_agent.sandbox_provider() == "bedrock"
            and sandbox_agent.bedrock_runtime_configured()
            and not settings.sandbox_agent_bedrock_configuration_errors()
        )
    return settings.SANDBOX_ENABLED and settings.SANDBOX_PROVIDER == "bedrock"


async def reconcile_runtime(spec: RuntimeSpec | None = None) -> dict[str, Any] | None:
    """Create or update a runtime (the chat sandbox's by default) to match settings; return it when READY.

    Does nothing (returns ``None``) unless the runtime is wanted
    (:func:`runtime_wanted`). With ``<prefix>_MANAGE_RUNTIME=false`` it changes
    nothing either: it checks the operator's runtime, so a problem is reported
    at startup rather than at the first sandbox, and returns ``None``.
    """
    from reporting.services.sandbox_backend import deployment_id

    spec = spec or sandbox_bedrock.sandbox_runtime()
    if not runtime_wanted(spec):
        return None
    if not spec.manage:
        await sandbox_bedrock.resolve_runtime_arn(spec)
        return None
    name = spec.name
    desired = desired_configuration(spec)
    summary = await sandbox_bedrock.run_blocking(sandbox_bedrock.find_runtime, spec)
    if summary is None:
        logger.info("Creating sandbox runtime %s", name)
        client = sandbox_bedrock.control_client()
        created = await sandbox_bedrock.run_blocking(
            client.create_agent_runtime,
            agentRuntimeName=name,
            description=spec.description,
            tags={"seizu:deployment": deployment_id()},
            clientToken=_client_token("create", name, desired),
            **desired,
        )
        runtime = await _wait_ready(str(created["agentRuntimeId"]))
    else:
        runtime_id = str(summary["agentRuntimeId"])
        runtime = await _get(runtime_id)
        if runtime.get("status") in {"CREATING", "UPDATING"}:
            runtime = await _wait_ready(runtime_id)
        elif runtime.get("status") == "CREATE_FAILED":
            raise RuntimeError(
                f"sandbox runtime {name!r} failed to create ({runtime.get('failureReason', '')}); delete it so "
                "Seizu can create it again"
            )
    # A new runtime needs the metadata setting Create does not accept, so this
    # also runs once right after creation.
    changed = differences(desired, runtime)
    if changed:
        runtime = await _update(runtime, desired, changed, spec)
    logger.info(
        "Sandbox runtime ready",
        extra={"runtime": name, "runtime_version": runtime.get("agentRuntimeVersion", "")},
    )
    return runtime


async def _reconcile_logged(spec: RuntimeSpec) -> None:
    try:
        await reconcile_runtime(spec)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception(
            "Sandbox runtime %s reconciliation failed; its Bedrock sandboxes are unavailable until it succeeds",
            spec.name,
        )


async def reconcile_in_background() -> None:
    """:func:`reconcile_runtime` for both runtimes, with failures logged rather than raised.

    Run as a task beside the worker: provisioning takes minutes, and the
    worker's other activities must not wait on it. Until a runtime is ready,
    opening one of its sandboxes fails the way it does with no runtime at all.
    The two are independent, so one failing does not hold up the other.
    """
    from reporting.services import sandbox_agent

    if sandbox_agent.sandbox_provider() == "bedrock" and (error := sandbox_agent.agent_config_error()) is not None:
        if sandbox_agent.bedrock_runtime_configured():
            logger.warning("The coding agent cannot run on Bedrock as configured: %s", error)
    await asyncio.gather(
        _reconcile_logged(sandbox_bedrock.sandbox_runtime()),
        _reconcile_logged(sandbox_bedrock.agent_runtime()),
    )


# ---------------------------------------------------------------------------
# A runtime an operator manages (SANDBOX_BEDROCK_MANAGE_RUNTIME=false)
# ---------------------------------------------------------------------------


def _describe_mount(mount: dict[str, Any]) -> str:
    if "s3BucketMount" in mount:
        s3 = mount["s3BucketMount"] or {}
        return f"s3://{s3.get('bucket', '')}/{s3.get('prefix', '')} at {s3.get('mountPath', '')}"
    if "sessionStorage" in mount:
        return f"session storage at {(mount['sessionStorage'] or {}).get('mountPath', '')}"
    return ", ".join(sorted(mount)) or "nothing"


def operator_runtime_findings(runtime: dict[str, Any], spec: RuntimeSpec | None = None) -> tuple[list[str], list[str]]:
    """``(problems, warnings)`` for serving ``spec``'s sandboxes from this runtime version.

    A problem makes the version unusable as configured: the workspace it mounts
    is not the one Seizu deletes and reaps (for the coding agent's runtime, it
    mounts one at all -- Seizu deletes nothing from it), it does not speak HTTP,
    or the chat sandbox's has internet access nobody accepted. A warning is
    worth an operator's attention but does not stop sandboxes.
    """
    from reporting import settings

    spec = spec or sandbox_bedrock.sandbox_runtime()
    problems: list[str] = []
    protocol = (runtime.get("protocolConfiguration") or {}).get("serverProtocol", "")
    if protocol != "HTTP":
        problems.append(f"its server protocol is {protocol or 'unset'}, not HTTP")
    wanted = _filesystem_configuration(spec)
    mounts = [dict(m) for m in runtime.get("filesystemConfigurations") or []]
    found = "; ".join(_describe_mount(m) for m in mounts) or "nothing"
    if wanted is None:
        if mounts:
            problems.append(
                f"it mounts {found}, but its sandboxes are discarded after every run and Seizu deletes nothing "
                "from a mounted workspace; remove the filesystem configuration"
            )
    elif not any(_matches(wanted, mount) for mount in mounts):
        problems.append(
            f"it must mount {_describe_mount(wanted)} ({spec.settings_prefix}_STORAGE={spec.storage}), "
            f"but mounts {found}"
        )
    network = (runtime.get("networkConfiguration") or {}).get("networkMode", "")
    # The coding agent's runtime is meant to reach the internet; only the chat
    # sandbox's is held to SANDBOX_ALLOW_INTERNET.
    if spec.kind == "sandbox" and network != "VPC" and not settings.SANDBOX_ALLOW_INTERNET:
        problems.append(
            f"it runs in {network or 'an unknown'} network mode, with internet access, and SANDBOX_ALLOW_INTERNET "
            "is false"
        )
    warnings: list[str] = []
    if not (runtime.get("metadataConfiguration") or {}).get("requireMMDSV2"):
        warnings.append("it does not require MMDSv2 (metadataConfiguration.requireMMDSV2)")
    return problems, warnings


def _runtime_id(arn: str) -> str:
    return arn.rsplit("/", 1)[-1]


async def check_operator_runtime(spec: RuntimeSpec | None = None) -> tuple[str, str, list[str]]:
    """``(runtime ARN, version, warnings)`` for the version Seizu's endpoint serves.

    Reads, never writes: the runtime (the chat sandbox's by default) is found by
    its ``<prefix>_RUNTIME_ARN`` (else by name), the endpoint its
    ``<prefix>_QUALIFIER`` names gives the live version, and that version must
    pass :func:`operator_runtime_findings`. Anything that makes it unusable
    raises :class:`sandbox_bedrock.SandboxRuntimeUnavailable`; a failed AWS call
    propagates.
    """
    spec = spec or sandbox_bedrock.sandbox_runtime()
    unavailable = sandbox_bedrock.SandboxRuntimeUnavailable
    client = sandbox_bedrock.control_client()
    qualifier = spec.qualifier
    if spec.arn:
        label = spec.arn
        runtime_id = _runtime_id(label)
    else:
        label = spec.name
        summary = await sandbox_bedrock.run_blocking(sandbox_bedrock.find_runtime, spec)
        if summary is None:
            raise unavailable(
                f"sandbox runtime {label!r} does not exist; with {spec.settings_prefix}_MANAGE_RUNTIME=false it is "
                "created outside Seizu"
            )
        runtime_id = str(summary["agentRuntimeId"])
    try:
        endpoint = await sandbox_bedrock.run_blocking(
            client.get_agent_runtime_endpoint, agentRuntimeId=runtime_id, endpointName=qualifier
        )
    except Exception as exc:
        if sandbox_bedrock._error_code(exc) == "ResourceNotFoundException":
            raise unavailable(f"sandbox runtime {label!r} or its endpoint {qualifier!r} does not exist") from exc
        raise
    status = endpoint.get("status", "")
    version = str(endpoint.get("liveVersion") or "")
    # An endpoint being moved keeps serving its live version until the move
    # completes.
    if status not in {"READY", "UPDATING"} or not version:
        raise unavailable(f"endpoint {qualifier!r} of sandbox runtime {label!r} is {status or 'not ready'}")
    runtime = dict(
        await sandbox_bedrock.run_blocking(
            client.get_agent_runtime, agentRuntimeId=runtime_id, agentRuntimeVersion=version
        )
    )
    if runtime.get("status") != "READY":
        raise unavailable(f"sandbox runtime {label!r} version {version} is {runtime.get('status') or 'not ready'}")
    problems, warnings = operator_runtime_findings(runtime, spec)
    if problems:
        raise unavailable(
            f"sandbox runtime {label!r} version {version} (endpoint {qualifier!r}) cannot serve sandboxes: "
            + "; ".join(problems)
        )
    return str(runtime["agentRuntimeArn"]), version, warnings
