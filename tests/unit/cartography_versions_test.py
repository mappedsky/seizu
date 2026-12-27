"""Seizu ships a cartography plugin and worker for the same cartography release (WF-026)."""

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKER_IMAGE = re.compile(r"ghcr\.io/mappedsky/seizu-cartography-worker:([\d.]+)")


def test_the_bundled_plugin_and_the_images_match():
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = {package["name"]: package["version"] for package in lock["package"] if "version" in package}
    plugin = versions["seizu-cartography-worker-plugin"]

    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    # A fourth number is a revision of ours, not a cartography release. The plugin's and the
    # worker's are independent: the worker lists the plugin versions it accepts.
    release = ".".join(plugin.split(".")[:3])
    (worker,) = WORKER_IMAGE.findall(services["seizu-cartography-worker"]["image"])
    assert worker.split(".")[:3] == release.split(".")
    assert services["cartography"]["image"].startswith(f"ghcr.io/cartography-cncf/cartography:{release}@sha256:")
