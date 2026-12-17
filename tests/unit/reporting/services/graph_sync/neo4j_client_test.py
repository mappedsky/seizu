"""Which credentials graph sync sends, and where."""

from unittest.mock import patch

import pytest

from reporting.services.graph_sync import neo4j_client
from reporting.services.graph_sync.neo4j_client import GraphSyncConfigurationError, resolve_auth

_QUERY = "bolt://query:7687"


def _settings(**overrides: object):
    values: dict[str, object] = {
        "NEO4J_URI": _QUERY,
        "NEO4J_USER": "reader",
        "NEO4J_PASSWORD": "reader-secret",
        "GRAPH_SYNC_NEO4J_URI": "",
        "GRAPH_SYNC_NEO4J_USER": "",
        "GRAPH_SYNC_NEO4J_PASSWORD": "",
        "GRAPH_SYNC_NEO4J_NO_AUTH": False,
    }
    values.update(overrides)
    stack = [patch(f"reporting.settings.{name}", value) for name, value in values.items()]
    for p in stack:
        p.start()
    return stack


@pytest.fixture(autouse=True)
def _stop_patches():
    yield
    patch.stopall()


def test_a_dedicated_user_is_used_wherever_it_connects():
    _settings(GRAPH_SYNC_NEO4J_URI="bolt://other:7687", GRAPH_SYNC_NEO4J_USER="sync", GRAPH_SYNC_NEO4J_PASSWORD="s")
    assert resolve_auth() == ("sync", "s")
    assert not neo4j_client.uses_query_identity()


@pytest.mark.parametrize("uri", ["", _QUERY])
def test_the_query_credentials_are_reused_only_for_the_query_server(uri):
    _settings(GRAPH_SYNC_NEO4J_URI=uri)
    assert resolve_auth() == ("reader", "reader-secret")
    assert neo4j_client.uses_query_identity()


def test_the_query_credentials_are_never_sent_to_another_server():
    _settings(GRAPH_SYNC_NEO4J_URI="bolt://elsewhere:7687")
    with pytest.raises(GraphSyncConfigurationError, match="GRAPH_SYNC_NEO4J_USER"):
        resolve_auth()


def test_another_server_without_credentials_must_be_explicit():
    _settings(GRAPH_SYNC_NEO4J_URI="bolt://elsewhere:7687", GRAPH_SYNC_NEO4J_NO_AUTH=True)
    assert resolve_auth() is None


def test_no_query_credentials_means_no_auth_on_the_query_server():
    _settings(NEO4J_USER="", NEO4J_PASSWORD="")
    assert resolve_auth() is None


def test_a_misconfiguration_builds_no_driver(mocker):
    _settings(GRAPH_SYNC_NEO4J_URI="bolt://elsewhere:7687")
    build = mocker.patch.object(neo4j_client.AsyncGraphDatabase, "driver")
    mocker.patch.object(neo4j_client, "_DRIVER", None)
    with pytest.raises(GraphSyncConfigurationError):
        neo4j_client._driver()
    build.assert_not_called()
