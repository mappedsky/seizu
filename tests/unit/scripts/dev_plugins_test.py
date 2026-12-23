"""What ``make plugin_enable`` writes, and that Python then prefers the checkout."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from reporting.workflow_plugins import ENTRY_POINT_GROUP
from scripts import dev_plugins, dev_s3

BASE = "docker-compose.yml"


def _plugin(directory: Path, name: str = "Example_Plugin", value: str = "example:NEW", layout: str = "src") -> Path:
    package = directory / layout / "example"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("NEW = 'checkout'\n")
    (directory / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "2.0"\n'
        f'[project.entry-points."{dev_plugins.ENTRY_POINT_GROUP}"]\nexample = "{value}"\n'
    )
    return directory


def _overlay(root: Path) -> dict:
    return json.loads((root / dev_plugins.OVERLAY).read_text().partition("\n")[2])


def test_the_entry_point_group_is_the_one_seizu_reads() -> None:
    assert dev_plugins.ENTRY_POINT_GROUP == ENTRY_POINT_GROUP


def test_both_services_get_the_checkout(tmp_path: Path) -> None:
    plugin = _plugin(tmp_path / "a $dir: x")
    assert dev_plugins.enable(plugin, tmp_path) == "example-plugin"
    services = _overlay(tmp_path)["services"]
    assert set(services) == {"seizu", "seizu-temporal-worker"}
    for service in services.values():
        metadata, source = service["volumes"]
        assert source["source"] == str(plugin / "src").replace("$", "$$")
        assert source["read_only"] and source["bind"] == {"create_host_path": False}
        assert service["environment"]["PYTHONPATH"] == f"{metadata['target']}:{source['target']}"
    assert dev_plugins.enabled_plugins(tmp_path) == {"example-plugin": str(plugin)}


@pytest.mark.parametrize("layout", ["src", "."])
def test_python_prefers_the_checkout_to_the_installed_version(tmp_path: Path, layout: str) -> None:
    installed = tmp_path / "installed"
    (installed / "example").mkdir(parents=True)
    (installed / "example" / "__init__.py").write_text("OLD = 'installed'\n")
    project = {"name": "example-plugin", "version": "1.0", "entry-points": {ENTRY_POINT_GROUP: {"old": "example:OLD"}}}
    dev_plugins.write_metadata(project, tmp_path / "old")
    next((tmp_path / "old").iterdir()).rename(installed / "example_plugin-1.0.dist-info")

    dev_plugins.enable(_plugin(tmp_path / "checkout", layout=layout), tmp_path)
    mounts = [volume["source"] for volume in _overlay(tmp_path)["services"]["seizu"]["volumes"]]
    code = (
        "from importlib.metadata import entry_points, version\n"
        f"print(version('example-plugin'), *[p.load() for p in entry_points(group='{ENTRY_POINT_GROUP}')"
        " if p.value.startswith('example:')])"
    )
    env = os.environ | {"PYTHONPATH": ":".join([*mounts, str(installed)])}
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert result.stdout.split() == ["2.0", "checkout"]


def test_plugins_are_enabled_and_disabled_one_by_one(tmp_path: Path) -> None:
    first = _plugin(tmp_path / "first", name="first")
    second = _plugin(tmp_path / "second", name="second")
    for plugin in (first, second, first):
        dev_plugins.enable(plugin, tmp_path)
    assert sorted(dev_plugins.enabled_plugins(tmp_path)) == ["first", "second"]
    # Also when its checkout is gone.
    (first / "pyproject.toml").unlink()
    assert dev_plugins.disable(first, tmp_path) == ["first"]
    assert list(dev_plugins.enabled_plugins(tmp_path)) == ["second"]
    with pytest.raises(dev_plugins.PluginError, match="is not enabled"):
        dev_plugins.disable(first, tmp_path)
    assert dev_plugins.disable(None, tmp_path) == ["second"]
    assert not (tmp_path / dev_plugins.OVERLAY).exists()
    assert dev_plugins.disable(None, tmp_path) == []


def test_a_directory_that_is_not_a_plugin_is_refused(tmp_path: Path) -> None:
    with pytest.raises(dev_plugins.PluginError, match="no pyproject.toml"):
        dev_plugins.enable(tmp_path, tmp_path)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
    with pytest.raises(dev_plugins.PluginError, match="not a workflow plugin"):
        dev_plugins.enable(tmp_path, tmp_path)
    assert not (tmp_path / dev_plugins.OVERLAY).exists()


def test_the_switch_keeps_other_overlays() -> None:
    current = f"{BASE}:docker-compose.arcadedb.yml:docker-compose.s3.yml"
    enabled = dev_s3.compose_file(current, True, dev_plugins.OVERLAY)
    assert enabled == f"{current}:{dev_plugins.OVERLAY}"
    assert dev_s3.compose_file(enabled, False, dev_plugins.OVERLAY) == current
