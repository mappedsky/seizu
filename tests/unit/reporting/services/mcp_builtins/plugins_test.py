"""The ``plugins__*`` tools, against a real store: what they save is the package."""

import json
from unittest.mock import patch

import pytest

from reporting.authnz import CurrentUser
from reporting.authnz.permissions import ALL_PERMISSIONS
from reporting.schema.plugins import PluginFile
from reporting.schema.report_config import User
from reporting.services import plugin_authoring, report_store
from reporting.services.mcp_builtins import find_builtin
from reporting.services.mcp_builtins.plugins import GROUP_DEF
from reporting.services.plugin_packages import PLUGIN_SCHEMA
from reporting.services.report_store.base import PluginRevisionConflict
from reporting.services.report_store.sql import SQLModelReportStore

_NOW = "2026-01-01T00:00:00+00:00"
_CURRENT = CurrentUser(
    user=User(user_id="u1", sub="s", iss="i", created_at=_NOW, last_login=_NOW),
    jwt_claims={},
    permissions=ALL_PERMISSIONS,
)
_MCP_JSON = (
    b'{"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json", '
    b'"mcpServers": {"github": {"type": "streamable-http", "url": "https://github.example/mcp"}}}'
)


@pytest.fixture
async def store(sqlite_schema_engine):
    engine = sqlite_schema_engine()
    sql_store = SQLModelReportStore()
    with (
        patch("reporting.services.report_store.sql._get_engine", return_value=engine),
        patch.object(report_store, "_store", sql_store),
    ):
        yield sql_store
    await engine.dispose()


async def _call(name: str, /, **args: object) -> dict:
    tool = find_builtin(f"plugins__{name}")
    assert tool is not None
    return await tool.handler(args, _CURRENT)


async def _install(**extra: bytes) -> None:
    """A package with files, front matter and settings the tools don't manage."""
    manifest = {
        "$schema": PLUGIN_SCHEMA,
        "name": "incident-response",
        "version": "1.0.0",
        "license": "MIT",
        "extensions": {
            # Written by releases that had skillsets.
            "com.mappedsky.seizu": {
                "legacySkillsetProjection": True,
                "skills": {"triage": {"title": "Triage", "triggers": ["triage this"]}},
            }
        },
    }
    files = {
        "plugin.json": json.dumps(manifest).encode(),
        "mcp.json": _MCP_JSON,
        "skills/triage/SKILL.md": (
            b"---\nname: triage\ndescription: Triage an alert\nlicense: MIT\n"
            b"allowed-tools: mcp__seizu__graph__query mcp__github__search\n---\nOld text."
        ),
        "skills/triage/references/guide.md": b"guide",
        **{path.replace("__", "/"): content for path, content in extra.items()},
    }
    await plugin_authoring.publish_package([PluginFile(path=p, content=c) for p, c in files.items()], "u1")


async def _files() -> dict[str, bytes]:
    return {item.path: item.content for item in await report_store.read_plugin_files("incident_response")}


async def test_an_edited_skill_is_what_the_plugin_and_chat_see(store):
    """The tool, the plugin editor and a rendered prompt all read one record (STO-022)."""
    await _install()

    saved = await _call("update_skill", plugin_id="incident_response", skill_id="triage", template="New text.")

    assert saved["template"] == "New text."
    assert saved["revision"] == 2
    assert (await report_store.get_plugin("incident_response")).current_revision == 2
    assert (await report_store.get_enabled_plugin_skill("incident_response", "triage")).template == "New text."
    listed = await _call("list_skills", plugin_id="incident_response")
    assert [item["template"] for item in listed["skills"]] == ["New text."]


async def test_an_edit_keeps_everything_it_was_not_given(store):
    await _install()
    before = await _files()

    saved = await _call("update_skill", plugin_id="incident_response", skill_id="triage", description="Better")

    assert saved["description"] == "Better"
    assert saved["template"] == "Old text."
    assert saved["title"] == "Triage"
    assert saved["triggers"] == ["triage this"]
    assert saved["allowed_tools"] == ["mcp__seizu__graph__query", "mcp__github__search"]
    after = await _files()
    assert after.keys() == before.keys()
    assert after["mcp.json"] == before["mcp.json"]
    assert after["skills/triage/references/guide.md"] == b"guide"
    assert b"license: MIT" in after["skills/triage/SKILL.md"]
    assert json.loads(after["plugin.json"])["license"] == "MIT"


async def test_create_plugin_then_skill(store):
    created = await _call("create", name="cloud-review", description="Review clouds")
    assert created["plugin_id"] == "cloud_review"

    skill = await _call(
        "create_skill",
        plugin_id="cloud_review",
        skill_id="public_buckets",
        title="Public buckets",
        description="Find public buckets",
        template="Look for them.",
        parameters=[{"name": "account", "type": "string"}],
        triggers=["public buckets"],
        allowed_tools=["graph__query"],
    )

    assert skill["portable_name"] == "public-buckets"
    assert skill["allowed_tools"] == ["mcp__seizu__graph__query"]
    assert "warnings" not in skill
    rendered = await _call(
        "render_skill", plugin_id="cloud_review", skill_id="public_buckets", arguments={"account": "prod"}
    )
    assert "Look for them." in rendered["text"]
    assert "prod" in rendered["text"]


async def test_create_refuses_a_name_that_is_taken_or_unusable(store):
    await _install()

    assert "already exists" in (await _call("create", name="incident-response"))["error"]
    assert "does not derive" in (await _call("create", name="Not A Name"))["error"]
    taken = await _call(
        "create_skill", plugin_id="incident_response", skill_id="triage", description="d", template="Replaced."
    )
    assert "already exists" in taken["error"]
    assert b"Old text." in (await _files())["skills/triage/SKILL.md"]


async def test_a_change_that_would_drop_the_skill_publishes_nothing(store):
    """The parser keeps a package whose skill is invalid; saving that would delete the skill."""
    await _install()

    result = await _call(
        "update_skill", plugin_id="incident_response", skill_id="triage", template="Use {% $undeclared %}."
    )

    assert "undeclared" in result["error"]
    assert (await report_store.get_plugin("incident_response")).current_revision == 1


async def test_an_unknown_seizu_tool_is_refused(store):
    """A skill declaring a tool that doesn't exist is hidden from everyone."""
    await _install()

    result = await _call(
        "update_skill",
        plugin_id="incident_response",
        skill_id="triage",
        allowed_tools=["graph__query", "graph__nonsense", "mcp__github__search"],
    )

    assert "mcp__seizu__graph__nonsense" in result["error"]
    assert "graph__query" not in result["error"]
    assert (await report_store.get_plugin("incident_response")).current_revision == 1


async def test_a_users_own_tool_can_be_declared(store):
    await _install()
    await store.create_toolset("assets", "Assets", "", True, "u1")
    await store.create_tool("assets", "owners", "Owners", "", "RETURN 1", [], True, "u1")

    saved = await _call(
        "update_skill", plugin_id="incident_response", skill_id="triage", allowed_tools=["assets__owners"]
    )

    assert saved["allowed_tools"] == ["mcp__seizu__assets__owners"]


async def test_an_empty_list_clears_a_field(store):
    await _install()

    saved = await _call("update_skill", plugin_id="incident_response", skill_id="triage", allowed_tools=[], triggers=[])

    assert saved["allowed_tools"] == []
    assert saved["triggers"] == []


async def test_a_concurrent_publish_is_not_overwritten(store):
    await _install()
    conflict = PluginRevisionConflict("incident_response")

    with patch.object(store, "publish_plugin", side_effect=conflict):
        result = await _call("update_skill", plugin_id="incident_response", skill_id="triage", template="Mine.")

    assert "changed while" in result["error"]


async def test_past_revisions_of_a_skill_can_be_read(store):
    await _install()
    await _call("update_skill", plugin_id="incident_response", skill_id="triage", template="New text.")

    past = await _call("get_skill", plugin_id="incident_response", skill_id="triage", revision=1)

    assert past["template"] == "Old text."
    assert past["revision"] == 1
    assert "enabled" not in past
    missing = await _call("get_skill", plugin_id="incident_response", skill_id="triage", revision=9)
    assert missing == {"error": "Plugin skill not found"}


async def test_deleting_a_skill_removes_its_files_and_nothing_else(store):
    await _install(**{"skills__triage-two__SKILL.md": b"---\nname: triage-two\ndescription: d\n---\nOther."})

    result = await _call("delete_skill", plugin_id="incident_response", skill_id="triage")

    assert result["deleted"] is True
    files = await _files()
    assert set(files) == {"plugin.json", "mcp.json", "skills/triage-two/SKILL.md"}
    assert json.loads(files["plugin.json"])["extensions"]["com.mappedsky.seizu"]["skills"] == {}
    again = await _call("delete_skill", plugin_id="incident_response", skill_id="triage")
    assert again == {"error": "Plugin skill not found"}


async def test_an_edit_leaves_a_disabled_skill_disabled(store):
    await _install()
    await _call("set_skill_enabled", plugin_id="incident_response", skill_id="triage", enabled=False)

    saved = await _call("update_skill", plugin_id="incident_response", skill_id="triage", template="New text.")

    assert saved["enabled"] is False


async def test_update_changes_the_manifest(store):
    await _install()

    updated = await _call("update", plugin_id="incident_response", description="Handles incidents", version="1.1.0")

    assert updated["description"] == "Handles incidents"
    assert updated["package_version"] == "1.1.0"
    assert (await _call("update", plugin_id="missing", description="d"))["error"] == "Plugin 'missing' not found"


async def test_every_write_asks_for_a_confirmation_that_says_what_it_does():
    targets = {}
    for tool in GROUP_DEF.tools:
        writes = not {"plugins:read", "skills:render"} & set(tool.required_permissions)
        assert writes == (tool.confirmation is not None), tool.name
        if tool.confirmation is not None:
            target = await tool.confirmation({"plugin_id": "p", "skill_id": "s"}, _CURRENT)
            targets[tool.name] = (target.action, target.resource_type, target.resource_id)

    assert targets["plugins__delete"] == ("delete", "plugin", "p")
    assert targets["plugins__update"] == ("update", "plugin", "p")
    assert targets["plugins__delete_skill"] == ("delete", "skill", "p__s")
    assert targets["plugins__update_skill"] == ("update", "skill", "p__s")


async def test_create_never_replaces_a_plugin_installed_meanwhile(store):
    """Whichever check the other writer slips past, its package stays."""
    await _install()
    installed = await store.get_plugin("incident_response")
    for unseen in (1, 2):  # by create_plugin's check, then by publish_package's too
        with patch.object(store, "get_plugin", side_effect=[None] * unseen + [installed] * 2):
            result = await _call("create", name="incident-response")
        assert "already exists" in result["error"]
    assert (await store.get_plugin("incident_response")).current_revision == 1
    assert await store.get_plugin_skill("incident_response", "triage") is not None


async def test_previewing_a_skill_needs_plugin_read(store):
    """A preview shows disabled skills, which rendering alone must not reach."""
    render = find_builtin("plugins__render_skill")
    assert render is not None
    assert set(render.required_permissions) == {"plugins:read", "skills:render"}


@pytest.mark.parametrize("extensions", [None, [], {"com.mappedsky.seizu": None}, {"other": 1}])
async def test_a_package_with_an_empty_extension_can_be_edited(store, extensions):
    manifest = {"$schema": PLUGIN_SCHEMA, "name": "plain", "version": "1.0.0", "extensions": extensions}
    skill = b"---\nname: %s\ndescription: Do it\n---\nBody."
    files = {
        "plugin.json": json.dumps(manifest).encode(),
        "skills/one/SKILL.md": skill % b"one",
        "skills/two/SKILL.md": skill % b"two",
    }
    await plugin_authoring.publish_package([PluginFile(path=p, content=c) for p, c in files.items()], "u1")

    assert (await _call("update_skill", plugin_id="plain", skill_id="one", title="First"))["title"] == "First"
    assert (await _call("delete_skill", plugin_id="plain", skill_id="two"))["deleted"] is True
    assert [item.skill_id for item in await store.list_plugin_skills("plain")] == ["one"]
