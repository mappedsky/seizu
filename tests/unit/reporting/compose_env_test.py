"""The composed deployment has to carry the settings its services read.

A setting that exists in ``settings.py`` but never reaches the container that
acts on it is indistinguishable from a setting that does not work: the operator
sets it, nothing changes, and nothing says why. Session reaping is the case that
went wrong -- it runs in the Temporal worker, whose ``environment`` block did
not list any of it.
"""

import pathlib
import re

_COMPOSE = pathlib.Path(__file__).resolve().parents[3] / "docker-compose.yml"

# Where the sweep runs; nothing else reads these.
_REAPER_SETTINGS = (
    "CHAT_SESSION_REAP_ENABLED",
    "CHAT_SESSION_REAP_IDLE_SECONDS",
    "CHAT_SESSION_REAP_INTERVAL_SECONDS",
    "SANDBOX_REAP_UNTAGGED",
    "SANDBOX_SESSION_TIMEOUT_SECONDS",
)

# Read by the worker's own reconcile loop, which skips scheduled chats entirely
# when it believes chat is off.
_WORKER_CHAT_FLAGS = ("CHAT_ENABLED", "CHAT_SCHEDULES_ENABLED")


def _service_environment(service: str) -> set[str]:
    """Env var names in one service's block, without a YAML dependency.

    Read as text on purpose: this asserts on what the file says, and a parser
    would happily normalize away the difference between a variable that is
    passed through and one that is missing.
    """
    text = _COMPOSE.read_text()
    start = text.index(f"\n  {service}:\n")
    rest = text[start + 1 :]
    end = re.search(r"\n  [a-z0-9-]+:\n", rest)
    block = rest[: end.start()] if end else rest
    env_start = block.index("\n    environment:\n")
    env_block = block[env_start + 1 :]
    env_end = re.search(r"\n    [a-z_]+:", env_block)
    env_lines = (env_block[: env_end.start()] if env_end else env_block).splitlines()
    names: set[str] = set()
    for line in env_lines:
        entry = line.strip()
        if not entry.startswith("- "):
            continue
        names.add(entry[2:].split("=", 1)[0].strip())
    return names


def test_the_worker_receives_every_reaper_setting() -> None:
    """The sweep runs only here, so this is the one service that must have them."""
    env = _service_environment("seizu-temporal-worker")
    assert set(_REAPER_SETTINGS) <= env


def test_the_worker_receives_the_chat_feature_flags() -> None:
    """The worker's reconcile loop skips scheduled chats when it believes chat is
    off, and it believes that whenever the flag is absent from its environment."""
    env = _service_environment("seizu-temporal-worker")
    assert set(_WORKER_CHAT_FLAGS) <= env


def test_no_service_configures_a_checkpoint_ttl() -> None:
    """The setting is gone (SBX-011): a checkpoint TTL empties conversations that
    still exist, which is retirement without any of the things retirement does.
    Compose used to pin 30 days on both services, colliding exactly with the
    reaper's own default."""
    assert "CHAT_CHECKPOINT_TTL_SECONDS" not in _COMPOSE.read_text()


def test_both_sandbox_creating_services_agree_on_the_deployment_id() -> None:
    """Interactive chat creates the sandboxes the worker reaps. If the id is set
    in one service and not the other, every sandbox is tagged for a deployment
    the reaper does not recognize, and nothing is ever collected."""
    for service in ("seizu", "seizu-temporal-worker"):
        assert "SEIZU_DEPLOYMENT_ID" in _service_environment(service), service


# Read wherever a sandbox is opened (web) and where the runtime is provisioned
# and sessions are reaped (worker).
_SANDBOX_PROVIDER_SETTINGS = (
    "SANDBOX_PROVIDER",
    "SANDBOX_BEDROCK_IMAGE",
    "SANDBOX_BEDROCK_ROLE_ARN",
    "SANDBOX_BEDROCK_SUBNETS",
    "SANDBOX_BEDROCK_SECURITY_GROUPS",
    "SANDBOX_BEDROCK_RUNTIME_NAME",
    "SANDBOX_BEDROCK_REGION",
    "SANDBOX_BEDROCK_QUALIFIER",
    "SANDBOX_BEDROCK_MANAGE_RUNTIME",
    "SANDBOX_BEDROCK_STORAGE",
    "SANDBOX_BEDROCK_S3_BUCKET",
    "SANDBOX_BEDROCK_S3_PREFIX",
    "SANDBOX_BEDROCK_S3_BUCKET_OWNER",
    "SANDBOX_BEDROCK_S3_BUCKET_REGION",
    "SANDBOX_BEDROCK_MAX_LIFETIME_SECONDS",
)


def test_web_and_worker_receive_the_sandbox_provider_settings() -> None:
    for service in ("seizu", "seizu-temporal-worker"):
        missing = set(_SANDBOX_PROVIDER_SETTINGS) - _service_environment(service)
        assert not missing, f"{service} lacks {sorted(missing)}"


def test_the_worker_receives_every_coding_agent_and_remediation_setting() -> None:
    """Remediation runs only in the worker, and its coding agent is configured
    entirely by the SANDBOX_AGENT_* and REMEDIATION_* families. Read from
    settings.py, so a setting added there must also be passed through here."""
    from reporting import settings

    wanted = {name for name in vars(settings) if re.match(r"(SANDBOX_AGENT|REMEDIATION)_[A-Z0-9_]+$", name)}
    missing = wanted - _service_environment("seizu-temporal-worker")
    assert not missing, f"seizu-temporal-worker lacks {sorted(missing)}"


def test_both_services_agree_on_graph_sync() -> None:
    """The web service writes the outbox and mounts the admin API; the worker
    drains it. One without the other either queues changes nothing applies or
    runs passes over an outbox nothing fills."""
    for service in ("seizu", "seizu-temporal-worker"):
        assert "GRAPH_SYNC_ENABLED" in _service_environment(service), service
    worker = _service_environment("seizu-temporal-worker")
    assert {
        "GRAPH_SYNC_INTERVAL_SECONDS",
        "GRAPH_SYNC_BATCH_SIZE",
        "GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS",
        "GRAPH_SYNC_MAX_ATTEMPTS",
        "GRAPH_SYNC_NEO4J_URI",
        "GRAPH_SYNC_NEO4J_USER",
        "GRAPH_SYNC_NEO4J_PASSWORD",
        "GRAPH_SYNC_NEO4J_NO_AUTH",
        "GRAPH_SYNC_MANAGE_SCHEMA",
        # Graph sync scopes every node to the installation and names it on the instance node.
        "SEIZU_DEPLOYMENT_ID",
        "SEIZU_PUBLIC_URL",
    } <= worker
    # Graph sync's write credentials stay off the web service, which never writes to the graph.
    assert not {"GRAPH_SYNC_NEO4J_USER", "GRAPH_SYNC_NEO4J_PASSWORD"} & _service_environment("seizu")


def test_the_trivy_worker_shares_no_network_with_the_databases() -> None:
    """A registry can send Trivy to any host it can reach (WF-027)."""

    def networks(service: str) -> set[str]:
        block = _COMPOSE.read_text().split(f"\n  {service}:\n", 1)[1]
        block = re.split(r"\n  [a-z0-9-]+:\n", block, maxsplit=1)[0]
        return set(re.findall(r"^      ([a-z-]+):", block.split("\n    networks:\n", 1)[1], re.MULTILINE))

    scanner = networks("seizu-trivy-worker")
    assert scanner == {"image-scan"}
    assert scanner <= networks("temporal")
    for service in ("neo4j", "postgres", "seizu", "sqs"):
        assert not scanner & networks(service)
