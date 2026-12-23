#!/usr/bin/env python3
"""Run local checkouts of workflow plugins in the dev stack (``make plugin_enable|plugin_disable``).

``enable <directory>`` puts a plugin's source first on the web service's and the
Temporal worker's ``PYTHONPATH``, so it is used in place of an installed version of
the same distribution, or as a new plugin. ``disable [directory]`` takes away one, or
all. The source is mounted, not copied: a restart of both services loads an edit.

Writes ``.compose/dev-plugins.yml``, which also remembers the checkouts, and lists it in
``COMPOSE_FILE`` in .env (previous copy kept as .env.bak). The plugin's distribution
metadata, by which Seizu finds plugins, is written to ``.compose/dev-plugins/`` from its
pyproject.toml; enable it again after changing its name, version or entry points. Nothing
is installed, so the plugin runs with the dependencies the image has. Standard library only;
run from the repository as ``python3 -m scripts.dev_plugins``.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any

from scripts import dev_s3

ROOT = dev_s3.ROOT
OVERLAY = ".compose/dev-plugins.yml"
METADATA = ".compose/dev-plugins"
SERVICES = ("seizu", "seizu-temporal-worker")
ENTRY_POINT_GROUP = "seizu.workflow_plugins"
# Where the plugins are in the containers.
TARGET = "/opt/dev-plugins"


class PluginError(Exception):
    """A directory that cannot be run as a workflow plugin."""


def read_project(directory: Path) -> dict[str, Any]:
    """The ``[project]`` table of a workflow plugin's pyproject.toml."""
    path = directory / "pyproject.toml"
    if not path.is_file():
        raise PluginError(f"{directory} has no pyproject.toml")
    try:
        project = tomllib.loads(path.read_text()).get("project", {})
    except tomllib.TOMLDecodeError as exc:
        raise PluginError(f"{path}: {exc}") from exc
    if not project.get("name"):
        raise PluginError(f"{path} has no project name")
    if not project.get("entry-points", {}).get(ENTRY_POINT_GROUP):
        raise PluginError(f'{path} has no [project.entry-points."{ENTRY_POINT_GROUP}"], so it is not a workflow plugin')
    return dict(project)


def distribution(project: dict[str, Any]) -> str:
    """The distribution's name, normalized as Python compares them."""
    return re.sub(r"[-_.]+", "-", project["name"]).lower()


def source_directory(directory: Path) -> Path:
    """The directory its packages are imported from."""
    source = directory / "src"
    return source if source.is_dir() else directory


def write_metadata(project: dict[str, Any], destination: Path) -> None:
    """Replace ``destination`` with what an installer would record about the distribution."""
    shutil.rmtree(destination, ignore_errors=True)
    # A plugin that takes its version from its VCS has none here.
    version = project.get("version", "0.0.0")
    info = destination / f"{distribution(project).replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {project['name']}\nVersion: {version}\n")
    points = "".join(f"{name} = {value}\n" for name, value in project["entry-points"][ENTRY_POINT_GROUP].items())
    (info / "entry_points.txt").write_text(f"[{ENTRY_POINT_GROUP}]\n{points}")


def _mount(source: Path, target: str) -> dict[str, Any]:
    return {
        "type": "bind",
        # Compose would interpolate a $.
        "source": str(source).replace("$", "$$"),
        "target": target,
        "read_only": True,
        # A checkout that was moved is an error, not a new empty directory.
        "bind": {"create_host_path": False},
    }


def overlay(plugins: dict[str, str], root: Path) -> dict[str, Any]:
    """The Compose file that runs these checkouts, by distribution name."""
    volumes: list[dict[str, Any]] = []
    path: list[str] = []
    for name, directory in sorted(plugins.items()):
        # Metadata first, before any an old build left in the source.
        for kind, source in (("metadata", root / METADATA / name), ("source", source_directory(Path(directory)))):
            volumes.append(_mount(source, f"{TARGET}/{name}/{kind}"))
            path.append(f"{TARGET}/{name}/{kind}")
    service = {"environment": {"PYTHONPATH": ":".join(path)}, "volumes": volumes}
    return {
        "x-dev-plugins": {name: directory.replace("$", "$$") for name, directory in plugins.items()},
        "services": dict.fromkeys(SERVICES, service),
    }


def enabled_plugins(root: Path) -> dict[str, str]:
    """The directory of each enabled checkout, by distribution name."""
    path = root / OVERLAY
    if not path.is_file():
        return {}
    recorded = json.loads(path.read_text().partition("\n")[2])["x-dev-plugins"]
    return {name: directory.replace("$$", "$") for name, directory in recorded.items()}


def _write(plugins: dict[str, str], root: Path) -> None:
    path = root / OVERLAY
    path.parent.mkdir(exist_ok=True)
    # JSON, which is YAML too, so that any path is quoted correctly.
    text = json.dumps(overlay(plugins, root), indent=2)
    path.write_text(f"# Written by scripts/dev_plugins.py (make plugin_enable). Do not edit.\n{text}\n")


def enable(directory: Path, root: Path = ROOT) -> str:
    """Run this checkout; returns its distribution name."""
    directory = directory.expanduser().resolve()
    project = read_project(directory)
    name = distribution(project)
    write_metadata(project, root / METADATA / name)
    _write(enabled_plugins(root) | {name: str(directory)}, root)
    return name


def disable(directory: Path | None, root: Path = ROOT) -> list[str]:
    """Stop running this checkout, or every one; returns their distribution names."""
    plugins = enabled_plugins(root)
    if directory is None:
        removed = sorted(plugins)
    else:
        # By path alone, as the checkout may be gone.
        wanted = str(directory.expanduser().resolve())
        removed = [name for name, path in plugins.items() if path == wanted]
        if not removed:
            raise PluginError(f"{wanted} is not enabled. Enabled: {', '.join(plugins.values()) or 'none'}")
    for name in removed:
        shutil.rmtree(root / METADATA / name, ignore_errors=True)
        del plugins[name]
    if plugins:
        _write(plugins, root)
    else:
        (root / OVERLAY).unlink(missing_ok=True)
        shutil.rmtree(root / METADATA, ignore_errors=True)
    return removed


def main() -> None:
    action, directory = (*sys.argv[1:], "", "")[:2]
    if action not in {"enable", "disable"} or (action == "enable" and not directory):
        sys.exit("usage: make plugin_enable PLUGIN=<directory> | make plugin_disable [PLUGIN=<directory>]")
    try:
        if action == "enable":
            print(f"Enabled {enable(Path(directory))} from {directory}.")
        else:
            removed = disable(Path(directory) if directory else None)
            print(f"Disabled {', '.join(removed) or 'nothing: no plugin checkout was enabled'}.")
    except PluginError as exc:
        sys.exit(str(exc))
    dev_s3.switch(bool(enabled_plugins(ROOT)), OVERLAY)


if __name__ == "__main__":
    main()
