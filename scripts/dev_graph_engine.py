#!/usr/bin/env python3
"""Choose the dev stack's graph database (``make neo4j_current|neo4j_latest|arcadedb``).

Every choice runs as the ``neo4j`` service on Bolt port 7687, so nothing that
connects to the graph changes address. Each sets in .env (previous copy kept as
.env.bak):

- ``COMPOSE_FILE``, which adds the engine's overlay to docker-compose.yml, keeping
  any that are not an engine's;
- ``GRAPH_DB_ENGINE``, which tells Seizu which engine it is talking to.

``neo4j_latest`` also pins ``NEO4J_LATEST_IMAGE_TAG``.

``arcadedb`` also generates, once, a password for each graph identity and keeps
it in .env: ``ARCADEDB_ROOT_PASSWORD`` (administration only, never given to a
service), ``NEO4J_USER``/``NEO4J_PASSWORD`` (Seizu's read-only query user),
``GRAPH_SYNC_NEO4J_USER``/``GRAPH_SYNC_NEO4J_PASSWORD`` (graph sync's writer)
and ``CARTOGRAPHY_NEO4J_USER``/``CARTOGRAPHY_NEO4J_PASSWORD``. It then writes
``.compose/arcadedb/config/server-users.jsonl`` with PBKDF2 hashes of them, so
no password reaches ArcadeDB's command line or environment. Neo4j runs without
authentication in dev and ignores the credentials, so they can stay set when
switching back.

The credentials are read as Compose resolves them (``docker compose config``:
quoting, comments, multiline values, interpolation and the invoking shell's
overrides), so the hashes match the passwords the services are given.

.env and .env.bak are kept readable by their owner only. Standard library only;
passwords are never printed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
EXAMPLE_FILE = ROOT / ".env.example"
ARCADEDB_CONFIG = ROOT / ".compose" / "arcadedb" / "config"
USERS_FILE = ARCADEDB_CONFIG / "server-users.jsonl"

NEO4J_LATEST_TAG = "2026.04.0"

ENGINES: dict[str, dict[str, str]] = {
    "neo4j_current": {"COMPOSE_FILE": "docker-compose.yml", "GRAPH_DB_ENGINE": "neo4j"},
    "neo4j_latest": {
        "COMPOSE_FILE": "docker-compose.yml:docker-compose.neo4j-latest.yml",
        "GRAPH_DB_ENGINE": "neo4j",
        "NEO4J_LATEST_IMAGE_TAG": NEO4J_LATEST_TAG,
    },
    "arcadedb": {"COMPOSE_FILE": "docker-compose.yml:docker-compose.arcadedb.yml", "GRAPH_DB_ENGINE": "arcadedb"},
}

#: (user setting, password setting, user name, ArcadeDB group on the neo4j database).
#: The groups are defined in .config/dev/arcadedb/server-groups.json.
ARCADEDB_IDENTITIES: tuple[tuple[str, str, str, str], ...] = (
    ("NEO4J_USER", "NEO4J_PASSWORD", "seizu", "reader"),
    ("GRAPH_SYNC_NEO4J_USER", "GRAPH_SYNC_NEO4J_PASSWORD", "graph_sync", "graph_sync"),
    ("CARTOGRAPHY_NEO4J_USER", "CARTOGRAPHY_NEO4J_PASSWORD", "cartography", "cartography"),
)
ROOT_PASSWORD = "ARCADEDB_ROOT_PASSWORD"

# ArcadeDB's own format: PBKDF2WithHmacSHA256$<iterations>$<salt>$<hash>, with
# the hash derived over the base64 salt text.
_ITERATIONS = 65536


def _write_private(path: Path, text: str) -> None:
    """Replace ``path`` with ``text``, readable by its owner only from the moment it exists."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    tmp.replace(path)


def _read() -> list[str]:
    if not ENV_FILE.exists():
        _write_private(ENV_FILE, EXAMPLE_FILE.read_text())
    return ENV_FILE.read_text().splitlines()


def _values(lines: list[str]) -> dict[str, str]:
    """The raw ``KEY=value`` lines of .env, for comparing what this script writes there."""
    values = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and not line.lstrip().startswith("#"):
            values[key.strip()] = value
    return values


def _credential_keys() -> list[str]:
    keys = [ROOT_PASSWORD]
    for user_key, password_key, _user, _group in ARCADEDB_IDENTITIES:
        keys += [user_key, password_key]
    return keys


def _resolved() -> dict[str, str]:
    """The identity settings as Compose gives them to the services: .env as it reads it, overridden by the shell.

    Read from Compose's structured output for a document naming only them, so a
    value is whole whatever it holds (newlines included).
    """
    document = "x-credentials:\n" + "".join(f"  {key}: ${{{key}:-}}\n" for key in _credential_keys()) + "services: {}\n"
    result = subprocess.run(
        ["docker", "compose", "--project-directory", str(ROOT), "-f", "-", "config", "--format", "json"],
        cwd=ROOT,
        input=document,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        sys.exit(f"docker compose config failed: {result.stderr.strip()}")
    credentials = json.loads(result.stdout).get("x-credentials") or {}
    return {key: str(credentials.get(key) or "") for key in _credential_keys()}


def _set(lines: list[str], key: str, value: str) -> list[str]:
    """Replace the first uncommented ``key=`` line, or append one."""
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("#") and line.partition("=")[0].strip() == key:
            lines[index] = f"{key}={value}"
            return lines
    return [*lines, f"{key}={value}"]


def _hash_password(password: str) -> str:
    salt = base64.b64encode(secrets.token_bytes(32)).decode()
    derived = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _ITERATIONS, 32)
    return f"PBKDF2WithHmacSHA256${_ITERATIONS}${salt}${base64.b64encode(derived).decode()}"


def _arcadedb_credentials(current: dict[str, str]) -> dict[str, str]:
    """The identity settings to write: generated where empty, kept where set."""
    wanted: dict[str, str] = {}
    if not current.get(ROOT_PASSWORD):
        wanted[ROOT_PASSWORD] = secrets.token_urlsafe(24)
    for user_key, password_key, user, _group in ARCADEDB_IDENTITIES:
        if not current.get(user_key):
            wanted[user_key] = user
        if not current.get(password_key):
            wanted[password_key] = secrets.token_urlsafe(24)
    return wanted


def _write_users_file(values: dict[str, str]) -> None:
    """Write the users ArcadeDB loads at start: root, then one per identity."""
    users = [{"name": "root", "password": _hash_password(values[ROOT_PASSWORD]), "databases": {"*": ["admin"]}}]
    for user_key, password_key, _user, group in ARCADEDB_IDENTITIES:
        users.append(
            {
                "name": values[user_key],
                "password": _hash_password(values[password_key]),
                "databases": {"neo4j": [group]},
            }
        )
    ARCADEDB_CONFIG.mkdir(parents=True, exist_ok=True)
    # The container's arcadedb user (uid 1000) reads it through a read-only
    # mount, and is rarely the host user, so it has to be world-readable. It
    # holds salted hashes only.
    ARCADEDB_CONFIG.chmod(0o755)
    tmp = USERS_FILE.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(user) + "\n" for user in users))
    tmp.chmod(0o644)
    tmp.replace(USERS_FILE)


def compose_file(engine: str, current: str) -> str:
    """The engine's files, then whatever else ``COMPOSE_FILE`` already lists."""
    engines = {name for settings in ENGINES.values() for name in settings["COMPOSE_FILE"].split(":")}
    others = [name for name in current.split(":") if name and name not in engines]
    return ":".join([ENGINES[engine]["COMPOSE_FILE"], *others])


def select(engine: str) -> list[str]:
    lines = _read()
    current = _values(lines)
    wanted = dict(ENGINES[engine])
    wanted["COMPOSE_FILE"] = compose_file(engine, current.get("COMPOSE_FILE", ""))
    changed = [key for key, value in wanted.items() if current.get(key) != value]
    if engine == "arcadedb":
        credentials = _arcadedb_credentials(_resolved())
        wanted |= credentials
        changed += list(credentials)
    for key in changed:
        lines = _set(lines, key, wanted[key])
    backup = ENV_FILE.with_suffix(".bak")
    if changed:
        _write_private(backup, ENV_FILE.read_text())
        _write_private(ENV_FILE, "\n".join(lines) + "\n")
    # Either may hold the graph passwords, whoever created it.
    for path in (ENV_FILE, backup):
        if path.exists():
            path.chmod(0o600)
    if engine == "arcadedb":
        _write_users_file(_resolved())
    return changed


def main() -> None:
    engine = sys.argv[1] if len(sys.argv) > 1 else ""
    if engine not in ENGINES:
        sys.exit(f"usage: dev_graph_engine.py {'|'.join(ENGINES)}")
    os.umask(0o022)
    changed = select(engine)
    if changed:
        print(f"Updated {', '.join(changed)} (previous .env: .env.bak).")
    else:
        print(".env already has these settings.")


if __name__ == "__main__":
    main()
