"""The dev switches share COMPOSE_FILE, so each must keep the others' files."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import dev_graph_engine  # noqa: E402
import dev_s3  # noqa: E402

BASE = "docker-compose.yml"
ARCADEDB = "docker-compose.arcadedb.yml"


@pytest.mark.parametrize(
    ("current", "enabled", "expected"),
    [
        ("", True, f"{BASE}:docker-compose.s3.yml"),
        (f"{BASE}:{ARCADEDB}:own.yml", True, f"{BASE}:{ARCADEDB}:own.yml:docker-compose.s3.yml"),
        (f"{BASE}:docker-compose.s3.yml", True, f"{BASE}:docker-compose.s3.yml"),
        (f"{BASE}:docker-compose.s3.yml:own.yml", False, f"{BASE}:own.yml"),
        ("", False, BASE),
    ],
)
def test_the_s3_switch_changes_only_its_own_file(current: str, enabled: bool, expected: str) -> None:
    assert dev_s3.compose_file(current, enabled) == expected


@pytest.mark.parametrize(
    ("engine", "current", "expected"),
    [
        ("arcadedb", "", f"{BASE}:{ARCADEDB}"),
        ("arcadedb", f"{BASE}:docker-compose.s3.yml", f"{BASE}:{ARCADEDB}:docker-compose.s3.yml"),
        ("neo4j_current", f"{BASE}:{ARCADEDB}:docker-compose.s3.yml", f"{BASE}:docker-compose.s3.yml"),
        ("neo4j_latest", f"{BASE}:{ARCADEDB}", f"{BASE}:docker-compose.neo4j-latest.yml"),
    ],
)
def test_choosing_a_graph_engine_keeps_other_overlays(engine: str, current: str, expected: str) -> None:
    assert dev_graph_engine.compose_file(engine, current) == expected
