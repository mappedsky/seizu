#!/usr/bin/env python3
"""Send Trivy reports through a local S3 server (``make s3_enable``).

``enable`` adds docker-compose.s3.yml to ``COMPOSE_FILE`` in .env and ``disable``
removes it; every other file there is kept. The overlay holds the whole
configuration, so nothing else in .env changes. The previous .env is kept as
.env.bak, and both stay readable by their owner only. Standard library only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
EXAMPLE_FILE = ROOT / ".env.example"

KEY = "COMPOSE_FILE"
BASE = "docker-compose.yml"
OVERLAY = "docker-compose.s3.yml"


def compose_file(current: str, enabled: bool, overlay: str = OVERLAY) -> str:
    """``COMPOSE_FILE`` with the overlay added last, or removed."""
    files = [name for name in (current or BASE).split(":") if name and name != overlay]
    return ":".join([*files, overlay] if enabled else files)


def _write_private(path: Path, text: str) -> None:
    """Replace ``path`` with ``text``, readable by its owner only from the moment it exists."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    tmp.replace(path)


def switch(enabled: bool, overlay: str = OVERLAY) -> bool:
    """List the overlay in .env, or not; False when it already was so."""
    if not ENV_FILE.exists():
        _write_private(ENV_FILE, EXAMPLE_FILE.read_text())
    text = ENV_FILE.read_text()
    lines = text.splitlines()
    # The first uncommented line, as Compose's other switches write it.
    index = next((i for i, line in enumerate(lines) if line.partition("=")[0].strip() == KEY), None)
    current = lines[index].partition("=")[2] if index is not None else ""
    wanted = compose_file(current, enabled, overlay)
    if wanted == (current or BASE):
        return False
    if index is None:
        lines.append(f"{KEY}={wanted}")
    else:
        lines[index] = f"{KEY}={wanted}"
    _write_private(ENV_FILE.with_suffix(".bak"), text)
    _write_private(ENV_FILE, "\n".join(lines) + "\n")
    return True


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in {"enable", "disable"}:
        sys.exit("usage: dev_s3.py enable|disable")
    if switch(action == "enable"):
        print(f"Updated {KEY} (previous .env: .env.bak).")
    else:
        print(".env already has these settings.")


if __name__ == "__main__":
    main()
