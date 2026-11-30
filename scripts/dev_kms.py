#!/usr/bin/env python3
"""Point the local stack's encryption at a KMS emulator (``make kms_enable``).

The ``kms`` Compose profile runs local-kms (https://github.com/nsmithuk/local-kms)
with one symmetric key, aliased ``alias/seizu-dev``, seeded from
``.compose/kms/seed.yaml``. The seed holds the key's material, so ciphertexts
survive restarts for as long as that file is kept; it is generated here with a
random key the first time and never replaced. It is a development key only.

``enable`` sets in .env (previous copy kept as .env.bak):

- ``KMS_EMULATOR_ENABLED=true``, which ``make up`` reads to add the profile;
- ``SESSION_TOKEN_KMS_KEY_ID`` and ``DELEGATED_TOKEN_KMS_KEY_ID`` to the alias;
- the ``ENCRYPTION_KMS_*`` endpoint, region and placeholder credentials the
  emulator needs (it ignores credentials, but boto signs every request).

``DELEGATED_TOKEN_ENCRYPTION_KEYS`` is left alone, so grants sealed before
still open. ``disable`` clears the KMS settings and the profile; whatever was
sealed under the emulator then stops opening (users sign in and reconnect
gateways again). Standard library only; key material is never printed.
"""

from __future__ import annotations

import os
import shutil
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
EXAMPLE_FILE = ROOT / ".env.example"
SEED_FILE = ROOT / ".compose" / "kms" / "seed.yaml"

ALIAS = "alias/seizu-dev"
SETTINGS = {
    "KMS_EMULATOR_ENABLED": "true",
    "SESSION_TOKEN_KMS_KEY_ID": ALIAS,
    "DELEGATED_TOKEN_KMS_KEY_ID": ALIAS,
    "ENCRYPTION_KMS_ENDPOINT_URL": "http://kms:8080",
    # Must match KMS_REGION on the kms service in docker-compose.yml.
    "ENCRYPTION_KMS_REGION": "us-east-1",
    "ENCRYPTION_KMS_ACCESS_KEY_ID": "local-kms",
    "ENCRYPTION_KMS_SECRET_ACCESS_KEY": "local-kms",
}


def _read() -> list[str]:
    if not ENV_FILE.exists():
        shutil.copyfile(EXAMPLE_FILE, ENV_FILE)
    return ENV_FILE.read_text().splitlines()


def _values(lines: list[str]) -> dict[str, str]:
    values = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and not line.lstrip().startswith("#"):
            values[key.strip()] = value
    return values


def _set(lines: list[str], key: str, value: str) -> list[str]:
    """Replace the first uncommented ``key=`` line, or append one."""
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("#") and line.partition("=")[0].strip() == key:
            lines[index] = f"{key}={value}"
            return lines
    return [*lines, f"{key}={value}"]


def _write(lines: list[str], changed: list[str]) -> list[str]:
    shutil.copyfile(ENV_FILE, ENV_FILE.with_suffix(".bak"))
    ENV_FILE.write_text("\n".join(lines) + "\n")
    return changed


def _ensure_seed() -> bool:
    """Create the seed once, readable by you alone; tighten one made before."""
    if SEED_FILE.exists():
        SEED_FILE.chmod(0o600)
        return False
    SEED_FILE.parent.mkdir(parents=True, exist_ok=True)
    key_id = str(uuid.uuid4())
    # Created 0600 rather than chmod-ed afterwards, so the key is never readable
    # by others. local-kms runs as root in its container and still reads it.
    fd = os.open(SEED_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as seed:
        seed.write(
            "# local-kms seed for the dev stack (scripts/dev_kms.py). Development only.\n"
            "# Deleting this file makes everything sealed under it unreadable.\n"
            "Keys:\n"
            "  Symmetric:\n"
            "    Aes:\n"
            "      - Metadata:\n"
            f"          KeyId: {key_id}\n"
            "        BackingKeys:\n"
            f"          - {os.urandom(32).hex()}\n"
            "Aliases:\n"
            f"  - AliasName: {ALIAS}\n"
            f"    TargetKeyId: {key_id}\n"
        )
    return True


def enable() -> list[str]:
    seeded = _ensure_seed()
    lines = _read()
    current = _values(lines)
    changed = [key for key, value in SETTINGS.items() if current.get(key) != value]
    for key in changed:
        lines = _set(lines, key, SETTINGS[key])
    if changed:
        _write(lines, changed)
    return (["seed.yaml"] if seeded else []) + changed


def disable() -> list[str]:
    lines = _read()
    current = _values(lines)
    wanted = {key: "" for key in SETTINGS} | {"KMS_EMULATOR_ENABLED": "false"}
    changed = [key for key, value in wanted.items() if key in current and current[key] != value]
    if "KMS_EMULATOR_ENABLED" not in current:
        changed.append("KMS_EMULATOR_ENABLED")
    for key in changed:
        lines = _set(lines, key, wanted[key])
    return _write(lines, changed) if changed else []


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in {"enable", "disable"}:
        sys.exit("usage: dev_kms.py enable|disable")
    changed = enable() if action == "enable" else disable()
    if changed:
        print(f"Updated {', '.join(changed)} (previous .env: .env.bak).")
    else:
        print(".env already has these settings.")


if __name__ == "__main__":
    main()
