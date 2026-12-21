"""The cartography plugin and images Seizu ships are for one cartography release (WF-026)."""

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKER_IMAGE = re.compile(r"ghcr\.io/mappedsky/seizu-cartography-worker:(\d+\.\d+\.\d+)")


def test_the_bundled_plugin_and_the_images_match():
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = {package["name"]: package["version"] for package in lock["package"] if "version" in package}
    plugin = versions["seizu-cartography-worker-plugin"]
    release = ".".join(plugin.split(".")[:3])

    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert WORKER_IMAGE.findall(services["seizu-cartography-worker"]["image"]) == [release]
    assert services["cartography"]["image"].startswith(f"ghcr.io/cartography-cncf/cartography:{release}@sha256:")
