"""Every writer of `allowed-tools` must emit what the resolver reads back.

A package names each dependency `mcp__<server>__<tool>`, Seizu's own included
(AGT-042), and an entry in any other shape is the consuming client's built-in:
portable metadata the resolver deliberately leaves alone. That makes a
declaration written in Seizu's *internal* vocabulary fail in the quietest way
available -- it resolves to nothing, reports nothing missing, and the skill
renders with no tools disclosed.

These tests hold the writers and the resolver together. They are driven off the
built-in registry rather than a fixed list, so a tool added later is covered
without anyone remembering to come back here.
"""

import pytest

from reporting import settings
from reporting.schema.external_mcp import ExternalMCPProxy
from reporting.schema.plugins import PluginFile
from reporting.services import external_mcp, mcp_runtime, plugin_packages
from reporting.services.mcp_builtins import registered_tool_names
from reporting.services.plugin_packages import (
    ParsedPlugin,
    allowed_tool_entries,
    allowed_tool_entry,
    parse_package,
)


def _builtin_tool_names() -> list[str]:
    """Every registered tool name, so coverage does not shrink with the config.

    `list_builtin_tools` drops a tool whose feature is off, which would quietly
    leave the sandbox group out of this contract wherever it is disabled.
    """
    return sorted(registered_tool_names())


# ---------------------------------------------------------------------------
# The converter itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool_ref", "expected"),
    [
        ("graph__query", "mcp__seizu__graph__query"),
        ("plugins__create_skill", "mcp__seizu__plugins__create_skill"),
        ("cve_analysis__get_recent_cves", "mcp__seizu__cve_analysis__get_recent_cves"),
        # Already a package declaration: applying the conversion twice is safe.
        ("mcp__seizu__graph__query", "mcp__seizu__graph__query"),
        ("mcp__github__search_code", "mcp__github__search_code"),
        # Seizu's internal name for an external tool. A package
        # may use another name for the server, so it is left alone and the parser
        # reports it.
        ("ext__github__search_code", "ext__github__search_code"),
        # The consumer's own built-ins, which are never ours to rewrite.
        ("Read", "Read"),
        ("Bash(git:*)", "Bash(git:*)"),
        ("WebSearch", "WebSearch"),
    ],
)
def test_allowed_tool_entry_qualifies_only_seizu_tool_names(tool_ref: str, expected: str) -> None:
    assert allowed_tool_entry(tool_ref) == expected


def test_every_builtin_tool_name_qualifies_and_parses_back() -> None:
    """The converter and `mcp_tool_ref` agree across the whole registry."""
    for name in _builtin_tool_names():
        entry = allowed_tool_entry(name)
        assert entry == f"{plugin_packages.SEIZU_TOOL_PREFIX}{name}"
        assert plugin_packages.mcp_tool_ref(entry) == (plugin_packages.SEIZU_MCP_SERVER_NAME, name)


def test_external_namespace_prefix_tracks_external_mcp() -> None:
    """`plugin_packages` copies the prefix to avoid an import cycle."""
    assert plugin_packages._EXTERNAL_NAMESPACE_PREFIX == external_mcp.NAMESPACE_PREFIX  # noqa: SLF001


# ---------------------------------------------------------------------------
# Writer -> reader, for every built-in tool there is
# ---------------------------------------------------------------------------


def test_every_builtin_declared_through_the_converter_resolves() -> None:
    names = _builtin_tool_names()
    parsed = _package_with_allowed_tools(" ".join(allowed_tool_entries(names)))

    assert _codes(parsed) == []
    resolved, missing = mcp_runtime._resolve_plugin_allowed_tools(parsed.skills[0], set(names))  # noqa: SLF001
    assert resolved == names
    assert missing == []


def test_a_declared_tool_the_caller_cannot_reach_is_reported_missing() -> None:
    """The resolution is real: it gates on the caller's inventory (AGT-061)."""
    parsed = _package_with_allowed_tools("mcp__seizu__graph__query mcp__seizu__plugins__create_skill")

    resolved, missing = mcp_runtime._resolve_plugin_allowed_tools(  # noqa: SLF001
        parsed.skills[0],
        {"graph__query"},
    )

    assert resolved == ["graph__query"]
    assert missing == ["mcp__seizu__plugins__create_skill"]


def test_allowed_tool_entries_maps_the_whole_list() -> None:
    assert allowed_tool_entries(["graph__query", "ext__x__y"]) == ["mcp__seizu__graph__query", "ext__x__y"]


# ---------------------------------------------------------------------------
# Parse-time diagnostics
# ---------------------------------------------------------------------------


def _package_with_allowed_tools(allowed: str, *, mcp_json: bytes | None = None) -> ParsedPlugin:
    files = [
        PluginFile(
            path="plugin.json",
            content=(
                b'{"$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json", '
                b'"name": "demo", "version": "0.0.1", "description": "Demo package", '
                b'"extensions": {"com.mappedsky.seizu": {"skills": {}}}}'
            ),
            media_type="application/json",
        ),
        PluginFile(
            path="skills/review/SKILL.md",
            content=(f"---\nname: review\ndescription: Review it\nallowed-tools: {allowed}\n---\nReview it.").encode(),
            media_type="text/markdown",
        ),
    ]
    if mcp_json is not None:
        files.append(PluginFile(path="mcp.json", content=mcp_json, media_type="application/json"))
    return parse_package(files)


def _codes(parsed) -> list[str]:
    return [item.code for item in parsed.diagnostics]


def test_a_bare_seizu_tool_name_is_reported_rather_than_silently_dropped() -> None:
    parsed = _package_with_allowed_tools("graph__query")

    assert parsed.valid  # a wrong declaration is not a broken package
    assert _codes(parsed) == ["unqualified_tool"]
    assert "mcp__seizu__graph__query" in parsed.diagnostics[0].message


def test_an_internal_external_tool_name_is_reported() -> None:
    parsed = _package_with_allowed_tools("ext__github__search_code")

    assert _codes(parsed) == ["unqualified_tool"]
    assert "mcp__<server>__<tool>" in parsed.diagnostics[0].message


def test_a_dependency_on_an_undeclared_mcp_server_is_reported() -> None:
    parsed = _package_with_allowed_tools("mcp__github__search_code")

    assert _codes(parsed) == ["undeclared_mcp_server"]


@pytest.mark.parametrize(
    ("mode", "codes"),
    [("none", []), ("lax", ["undeclared_mcp_server"]), ("strict", ["undeclared_mcp_server"])],
)
def test_an_undeclared_server_is_shown_only_where_a_declaration_is_needed(mocker, mode, codes) -> None:
    mocker.patch.object(settings, "MCP_EXTERNAL_PLUGIN_URL_MATCH_MODE", settings.ExternalPluginURLMatchMode(mode))

    assert _codes(_package_with_allowed_tools("mcp__github__search_code").response()) == codes


def test_validation_does_not_reveal_which_proxies_are_configured(mocker) -> None:
    """`plugins:read` may validate a package without being allowed to list proxies."""
    responses = []
    for enabled in (True, False):
        proxy = ExternalMCPProxy(name="github", url="https://github.example/mcp", enabled=enabled)
        mocker.patch.object(settings, "MCP_EXTERNAL_PROXIES", [proxy])
        responses.append(_package_with_allowed_tools("mcp__github__search_code mcp__absent__search").response())

    assert responses[0] == responses[1]
    assert _codes(responses[0]) == []


def test_a_declared_mcp_server_is_not_reported() -> None:
    parsed = _package_with_allowed_tools(
        "mcp__github__search_code",
        mcp_json=(
            b'{"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json", '
            b'"mcpServers": {"github": {"type": "streamable-http", "url": "https://github.example/mcp"}}}'
        ),
    )

    assert _codes(parsed) == []


@pytest.mark.parametrize("allowed", ["mcp__seizu__graph__query", "Read", "WebSearch", "Bash(git:*)"])
def test_correct_and_portable_declarations_are_not_reported(allowed: str) -> None:
    assert _codes(_package_with_allowed_tools(allowed)) == []
