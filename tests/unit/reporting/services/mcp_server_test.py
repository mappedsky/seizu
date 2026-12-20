"""Unit tests for reporting/services/mcp_server.py."""

import contextlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from reporting.authnz.permissions import ALL_PERMISSIONS
from reporting.schema.mcp_config import SkillItem, ToolItem, ToolParamDef, ToolsetListItem
from reporting.schema.report_config import User
from reporting.services import mcp_server as mcp_module
from reporting.services.mcp_server import (
    _build_mcp_server,
    _build_oauth_metadata,
    _mcp_permissions,
    _oauth_registration_handler,
)
from tests.unit.reporting.services import mcp_dispatch


@pytest.fixture
def form_mode():
    """The existing suite covers the in-client form flow."""
    with patch.object(mcp_module.settings, "MCP_CONFIRMATION_ELICITATION_MODE", "form"):
        yield


@pytest.fixture
def confirmation_store():
    """Exercise the confirmation service with owner-scoped, atomic store operations."""
    from reporting.services import action_confirmations

    records = {}

    async def create(record):
        records[record.confirmation_id] = record
        return record

    async def get(confirmation_id, user_id):
        record = records.get(confirmation_id)
        return record if record and record.user_id == user_id else None

    async def find(**scope):
        statuses = scope.pop("statuses", ("approved", "denied"))
        return next(
            (
                r
                for r in sorted(records.values(), key=lambda r: r.status == "approved", reverse=True)
                if r.status in statuses
                and not action_confirmations.is_expired(r)
                and all(getattr(r, key) == value for key, value in scope.items())
            ),
            None,
        )

    async def decide(*, confirmation_id, user_id, decision, allow_denial_reversal=False):
        assert allow_denial_reversal is False
        record = await get(confirmation_id, user_id)
        if record and record.status == "pending" and not action_confirmations.is_expired(record):
            records[confirmation_id] = record.model_copy(update={"status": decision, "decided_by": user_id})
            return records[confirmation_id]
        return None

    async def claim(confirmation_id, user_id):
        record = await get(confirmation_id, user_id)
        if record and record.status == "approved" and not action_confirmations.is_expired(record):
            records[confirmation_id] = record.model_copy(update={"status": "executed"})
            return records[confirmation_id]
        return None

    async def count_denials(*, user_id, source, session_key, tool_name, target, arguments_hash):
        denials = [
            r
            for r in records.values()
            if r.user_id == user_id
            and r.source == source
            and r.session_key == session_key
            and r.status == "denied"
            and not action_confirmations.is_expired(r)
        ]
        exact = [
            r
            for r in denials
            if r.tool_name == tool_name
            and r.action == target.action
            and r.resource_type == target.resource_type
            and r.resource_id == target.resource_id
            and r.arguments_hash == arguments_hash
        ]
        return len(denials), len(exact)

    with (
        patch.object(mcp_module.report_store, "count_action_confirmation_denials", side_effect=count_denials),
        patch.object(mcp_module.report_store, "create_action_confirmation", side_effect=create),
        patch.object(mcp_module.report_store, "get_action_confirmation", side_effect=get),
        patch.object(mcp_module.report_store, "find_action_confirmation_grant", side_effect=find),
        patch.object(mcp_module.report_store, "decide_action_confirmation", side_effect=decide) as decisions,
        patch.object(mcp_module.report_store, "claim_action_confirmation_for_execution", side_effect=claim),
        patch.object(mcp_module.report_store, "pin_report", return_value=True) as execute,
    ):
        yield records, decisions, execute


async def _call_confirmation_tool(client, *, capability=None, continuation=None, arguments=None):
    params = {
        "name": "reports__pin",
        "arguments": arguments or {"report_id": "r1", "pinned": True},
        "_meta": {
            **_MODERN_META,
            "io.modelcontextprotocol/clientCapabilities": capability or {"elicitation": {"form": {}}},
        },
        **(continuation or {}),
    }
    response = await client.post(
        "/api/v1/mcp",
        headers={
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": _MODERN_VERSION,
            "MCP-Method": "tools/call",
            "MCP-Name": "reports__pin",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
    )
    assert response.status_code == 200
    return response.json()["result"]


def _confirmation_response(result, response):
    return {"requestState": result["requestState"], "inputResponses": {result["requestState"]: response}}


async def test_form_confirmation_accepts_and_claims_once_over_http(form_mode, confirmation_store):
    records, decisions, execute = confirmation_store
    async with _mcp_http_client() as client:
        requested = await _call_confirmation_tool(client)
        assert requested["resultType"] == "input_required"
        form = requested["inputRequests"][requested["requestState"]]
        assert form["method"] == "elicitation/create"
        assert form["params"]["mode"] == "form"
        assert '"report_id": "r1"' in form["params"]["message"]
        assert form["params"]["requestedSchema"]["properties"] == {}
        # The three actions have different durability, so the form says which is which.
        assert "Decline refuses this attempt; retries are limited" in form["params"]["message"]
        assert "Cancel leaves it undecided" in form["params"]["message"]
        execute.assert_not_awaited()
        continuation = _confirmation_response(requested, {"action": "accept"})
        result = await _call_confirmation_tool(client, continuation=continuation)
        assert result["isError"] is False
        assert json.loads(result["content"][0]["text"])["pinned"] is True
        await _call_confirmation_tool(client, continuation=continuation)
    execute.assert_awaited_once()
    decisions.assert_awaited_once()
    record = records[requested["requestState"]]
    assert record.status == "executed"
    assert record.decided_by == "u1"


@pytest.mark.parametrize(
    "response,status",
    [
        ({"action": "decline"}, "denied"),
        ({"action": "cancel"}, "pending"),
    ],
)
async def test_form_confirmation_does_not_execute_without_approval(form_mode, confirmation_store, response, status):
    records, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        requested = await _call_confirmation_tool(client)
        result = await _call_confirmation_tool(client, continuation=_confirmation_response(requested, response))
        assert result.get("resultType") != "input_required"
    assert records[requested["requestState"]].status == status
    execute.assert_not_awaited()


@pytest.mark.parametrize("action", ["accept", "decline"])
async def test_denied_form_can_retry_once(form_mode, confirmation_store, action):
    records, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        first = await _call_confirmation_tool(client)
        await _call_confirmation_tool(client, continuation=_confirmation_response(first, {"action": "decline"}))
        assert len(records) == 1
        retry = await _call_confirmation_tool(client)
        assert retry["requestState"] != first["requestState"]
        result = await _call_confirmation_tool(client, continuation=_confirmation_response(retry, {"action": action}))
        if action == "decline":
            result = await _call_confirmation_tool(client)
            assert result.get("resultType") != "input_required"
            assert json.loads(result["content"][0]["text"])["status"] == "denied"
            execute.assert_not_awaited()
        else:
            assert result["isError"] is False
            execute.assert_awaited_once()
        assert len(records) == 2


async def test_session_budget_blocks_varied_form_arguments(form_mode, confirmation_store):
    records, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        for index in range(5):
            arguments = {"report_id": f"r{index}", "pinned": True}
            requested = await _call_confirmation_tool(client, arguments=arguments)
            await _call_confirmation_tool(
                client, arguments=arguments, continuation=_confirmation_response(requested, {"action": "decline"})
            )
        result = await _call_confirmation_tool(client, arguments={"report_id": "new", "pinned": True})
    assert result["isError"] is True
    assert json.loads(result["content"][0]["text"])["block_reason"] == "confirmation_denial_limit"
    assert len(records) == 5
    execute.assert_not_awaited()


async def test_form_confirmation_distinguishes_a_stale_record_from_a_mismatch(form_mode, confirmation_store):
    """An expired record is invisible to the resolver, so its id is stale, not wrong."""
    records, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        requested = await _call_confirmation_tool(client)
        stale = requested["requestState"]
        records[stale] = records[stale].model_copy(update={"expires_at": "2000-01-01T00:00:00+00:00"})
        result = await _call_confirmation_tool(
            client, continuation=_confirmation_response(requested, {"action": "accept"})
        )
    assert result["isError"] is True
    assert "no longer available" in result["content"][0]["text"]
    execute.assert_not_awaited()


async def test_form_confirmation_rejects_a_response_for_another_confirmation(form_mode, confirmation_store):
    _, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        await _call_confirmation_tool(client)
        result = await _call_confirmation_tool(
            client,
            continuation={
                "requestState": "not-a-confirmation",
                "inputResponses": {"not-a-confirmation": {"action": "accept"}},
            },
        )
    assert result["isError"] is True
    assert "does not match this action" in result["content"][0]["text"]
    execute.assert_not_awaited()


@pytest.mark.parametrize("failure", ["expired_decision", "failed_claim", "missing_response"])
async def test_form_confirmation_requires_a_live_claim(form_mode, confirmation_store, failure):
    _, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        requested = await _call_confirmation_tool(client)
        continuation = _confirmation_response(requested, {"action": "accept"})
        with contextlib.ExitStack() as stack:
            if failure == "expired_decision":
                stack.enter_context(
                    patch.object(mcp_module.action_confirmations, "decide_confirmation", return_value=None)
                )
            elif failure == "failed_claim":
                stack.enter_context(
                    patch.object(mcp_module.report_store, "claim_action_confirmation_for_execution", return_value=None)
                )
            else:
                continuation["inputResponses"] = {}
            result = await _call_confirmation_tool(client, continuation=continuation)
        assert result.get("resultType") != "input_required"
    execute.assert_not_awaited()


async def test_legacy_confirmation_retains_browser_url(form_mode, confirmation_store):
    _, decisions, execute = confirmation_store
    async with _mcp_http_client() as client:
        response = await client.post(
            "/api/v1/mcp",
            headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "reports__pin", "arguments": {"report_id": "r1", "pinned": True}},
            },
        )
    payload = json.loads(response.json()["result"]["content"][0]["text"])
    assert payload["confirmation_required"] is True
    assert "/app/confirmations/" in payload["confirmation_url"]
    decisions.assert_not_awaited()
    execute.assert_not_awaited()


@pytest.mark.parametrize("change", ["arguments", "state", "owner", "session", "expiry", "permissions"])
async def test_form_confirmation_rejects_changed_scope(form_mode, confirmation_store, change):
    records, decisions, execute = confirmation_store
    async with _mcp_http_client() as client:
        requested = await _call_confirmation_tool(client)
        record = records[requested["requestState"]]
        continuation = _confirmation_response(requested, {"action": "accept"})
        arguments = None
        if change == "arguments":
            arguments = {"report_id": "r1", "pinned": False}
        elif change == "state":
            continuation["requestState"] = "unrelated"
        elif change == "owner":
            records[record.confirmation_id] = record.model_copy(update={"user_id": "someone-else"})
        elif change == "session":
            records[record.confirmation_id] = record.model_copy(update={"session_key": "another-session"})
        elif change == "expiry":
            records[record.confirmation_id] = record.model_copy(
                update={"expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()}
            )
        with contextlib.ExitStack() as stack:
            if change == "permissions":
                stack.enter_context(patch("reporting.authnz.permissions.ALL_PERMISSIONS", frozenset({"reports:read"})))
            await _call_confirmation_tool(client, continuation=continuation, arguments=arguments)
    execute.assert_not_awaited()
    decisions.assert_not_awaited()


# URL mode needs the capability named: a bare {} is form-only.
_URL_CAPABLE = {"elicitation": {"url": {}}}
_BOTH_CAPABLE = {"elicitation": {"form": {}, "url": {}}}


@pytest.fixture
def url_mode():
    with patch.object(mcp_module.settings, "MCP_CONFIRMATION_ELICITATION_MODE", "url"):
        yield


async def test_url_confirmation_points_at_the_confirmation_page(url_mode, confirmation_store):
    _, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        requested = await _call_confirmation_tool(client, capability=_URL_CAPABLE)
        form = requested["inputRequests"][requested["requestState"]]
    assert form["params"]["mode"] == "url"
    assert "/app/confirmations/" in form["params"]["url"]
    assert requested["requestState"] == form["params"]["url"].rsplit("/", 1)[-1]
    execute.assert_not_awaited()


async def test_url_confirmation_ignores_an_approval_the_client_invented(url_mode, confirmation_store):
    """The client cannot decide a URL confirmation: only Seizu's own UI can."""
    records, decisions, execute = confirmation_store
    async with _mcp_http_client() as client:
        requested = await _call_confirmation_tool(client, capability=_URL_CAPABLE)
        result = await _call_confirmation_tool(
            client, capability=_URL_CAPABLE, continuation=_confirmation_response(requested, {"action": "accept"})
        )
    assert json.loads(result["content"][0]["text"])["status"] == "pending"
    assert records[requested["requestState"]].status == "pending"
    decisions.assert_not_awaited()
    execute.assert_not_awaited()


async def test_url_confirmation_executes_once_approved_in_seizu(url_mode, confirmation_store):
    records, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        requested = await _call_confirmation_tool(client, capability=_URL_CAPABLE)
        approved = records[requested["requestState"]].model_copy(update={"status": "approved"})
        records[requested["requestState"]] = approved
        result = await _call_confirmation_tool(
            client, capability=_URL_CAPABLE, continuation=_confirmation_response(requested, {"action": "accept"})
        )
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"])["pinned"] is True
    execute.assert_awaited_once()


@pytest.mark.parametrize(
    "permissions,expected_mode",
    [
        (frozenset({"reports:read", "reports:write", "chat:bypass_permissions"}), "form"),
        (frozenset({"reports:read", "reports:write"}), "url"),
    ],
)
async def test_permission_mode_follows_the_bypass_permission(confirmation_store, permissions, expected_mode):
    _, _, execute = confirmation_store
    with (
        patch.object(mcp_module.settings, "MCP_CONFIRMATION_ELICITATION_MODE", "permission"),
        patch("reporting.authnz.permissions.ALL_PERMISSIONS", permissions),
    ):
        async with _mcp_http_client() as client:
            requested = await _call_confirmation_tool(client, capability=_BOTH_CAPABLE)
    assert requested["inputRequests"][requested["requestState"]]["params"]["mode"] == expected_mode
    execute.assert_not_awaited()


@pytest.mark.parametrize("capability", [{"elicitation": {"form": {}}}, {"elicitation": {}}])
async def test_configured_url_mode_is_never_downgraded_to_a_form(url_mode, confirmation_store, capability):
    """An operator requiring the URL flow must not get a client-answerable dialog."""
    _, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        result = await _call_confirmation_tool(client, capability=capability)
    assert result.get("resultType") != "input_required"
    assert json.loads(result["content"][0]["text"])["confirmation_required"] is True
    execute.assert_not_awaited()


async def test_elicitation_can_be_turned_off(confirmation_store):
    _, _, execute = confirmation_store
    with patch.object(mcp_module.settings, "MCP_CONFIRMATION_ELICITATION_MODE", "off"):
        async with _mcp_http_client() as client:
            result = await _call_confirmation_tool(client)
    assert result.get("resultType") != "input_required"
    assert "/app/confirmations/" in json.loads(result["content"][0]["text"])["confirmation_url"]
    execute.assert_not_awaited()


@pytest.mark.parametrize("elicitation,expected_form", [({}, True), ({"url": {}}, False), (None, False)])
async def test_form_confirmation_capability_negotiation(form_mode, confirmation_store, elicitation, expected_form):
    _, _, execute = confirmation_store
    async with _mcp_http_client() as client:
        result = await _call_confirmation_tool(client, capability={"elicitation": elicitation})
    if expected_form:
        assert result["resultType"] == "input_required"
    else:
        payload = json.loads(result["content"][0]["text"])
        assert payload["confirmation_required"] is True
        assert "/app/confirmations/" in payload["confirmation_url"]
    execute.assert_not_awaited()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_NOW = "2024-01-01T00:00:00+00:00"


def _toolset(toolset_id: str = "ts1", name: str = "mytoolset", enabled: bool = True):
    return ToolsetListItem(
        toolset_id=toolset_id,
        name=name,
        description="",
        enabled=enabled,
        current_version=1,
        created_at=_NOW,
        updated_at=_NOW,
        created_by="user@example.com",
    )


def _tool(
    tool_id: str = "t1",
    toolset_id: str = "ts1",
    name: str = "mytool",
    enabled: bool = True,
    parameters=None,
    cypher: str = "MATCH (n) RETURN n LIMIT 1",
):
    return ToolItem(
        tool_id=tool_id,
        toolset_id=toolset_id,
        name=name,
        description="A test tool",
        cypher=cypher,
        parameters=parameters or [],
        enabled=enabled,
        current_version=1,
        created_at=_NOW,
        updated_at=_NOW,
        created_by="user@example.com",
    )


def _skill(
    skill_id: str = "summarize",
    skillset_id: str = "prompts",
    name: str = "Summarize",
    enabled: bool = True,
    parameters=None,
    template: str = "Summarize {% $topic %} in {% $count %} bullets.",
):
    return SkillItem(
        skill_id=skill_id,
        skillset_id=skillset_id,
        name=name,
        description="A test skill",
        template=template,
        parameters=parameters or [],
        enabled=enabled,
        current_version=1,
        created_at=_NOW,
        updated_at=_NOW,
        created_by="user@example.com",
    )


async def _list_tools(server, permissions=ALL_PERMISSIONS):
    """Call the registered list_tools handler."""
    token = _mcp_permissions.set(permissions)
    try:
        result = await mcp_dispatch.list_tools(server)
    finally:
        _mcp_permissions.reset(token)
    return result.tools


async def _call_tool(server, name, arguments=None, permissions=ALL_PERMISSIONS):
    """Call the registered call_tool handler and return the text content list."""
    token = _mcp_permissions.set(permissions)
    try:
        result = await mcp_dispatch.call_tool(server, name, arguments)
    finally:
        _mcp_permissions.reset(token)
    return result.content


async def _list_prompts(server, permissions=ALL_PERMISSIONS):
    """Call the registered list_prompts handler."""
    token = _mcp_permissions.set(permissions)
    try:
        result = await mcp_dispatch.list_prompts(server)
    finally:
        _mcp_permissions.reset(token)
    return result.prompts


async def _get_prompt(server, name, arguments=None, permissions=ALL_PERMISSIONS):
    """Call the registered get_prompt handler."""
    token = _mcp_permissions.set(permissions)
    try:
        return await mcp_dispatch.get_prompt(server, name, arguments)
    finally:
        _mcp_permissions.reset(token)


# ---------------------------------------------------------------------------
# list_tools
# ---------------------------------------------------------------------------


async def test_list_tools_includes_builtin_schema_tool():
    with (
        patch(
            "reporting.services.mcp_server.report_store.list_enabled_tools",
            new_callable=AsyncMock,
            return_value=[],
        ),
        patch(
            "reporting.services.mcp_server.report_store.list_toolsets",
            new_callable=AsyncMock,
            return_value=[],
        ),
    ):
        server = _build_mcp_server()
        tools = await _list_tools(server)
        names = [t.name for t in tools]
        assert "graph__schema" in names
        assert "graph__query" in names


async def test_list_tools_includes_user_defined_tool():
    ts = _toolset()
    tool = _tool()
    with (
        patch(
            "reporting.services.mcp_server.report_store.list_enabled_tools",
            new_callable=AsyncMock,
            return_value=[tool],
        ),
        patch(
            "reporting.services.mcp_server.report_store.list_toolsets",
            new_callable=AsyncMock,
            return_value=[ts],
        ),
    ):
        server = _build_mcp_server()
        tools = await _list_tools(server)
        names = [t.name for t in tools]
        assert "ts1__t1" in names


async def test_list_tools_with_parameters_builds_schema():
    ts = _toolset()
    tool = _tool(
        parameters=[
            ToolParamDef(
                name="limit",
                type="integer",
                description="Max rows",
                required=True,
            )
        ]
    )
    with (
        patch(
            "reporting.services.mcp_server.report_store.list_enabled_tools",
            new_callable=AsyncMock,
            return_value=[tool],
        ),
        patch(
            "reporting.services.mcp_server.report_store.list_toolsets",
            new_callable=AsyncMock,
            return_value=[ts],
        ),
    ):
        server = _build_mcp_server()
        tools = await _list_tools(server)
        user_tool = next(t for t in tools if t.name == "ts1__t1")
        assert "limit" in user_tool.input_schema["properties"]
        assert user_tool.input_schema["required"] == ["limit"]


async def test_list_tools_store_error_returns_builtins_only():
    with (
        patch(
            "reporting.services.mcp_server.report_store.list_enabled_tools",
            new_callable=AsyncMock,
            side_effect=RuntimeError("db down"),
        ),
        patch(
            "reporting.services.mcp_server.report_store.list_toolsets",
            new_callable=AsyncMock,
            return_value=[],
        ),
    ):
        server = _build_mcp_server()
        tools = await _list_tools(server)
        names = [t.name for t in tools]
        assert "graph__schema" in names
        assert "graph__query" in names
        # All tool names follow the <group>__<action> convention — no user
        # tools were added because the store raised.
        assert all("__" in n for n in names)
        # Every surfaced tool is from a built-in group.
        from reporting.services.mcp_builtins import list_builtin_tools

        builtin_names = {t.name for t in list_builtin_tools()}
        assert set(names) <= builtin_names


# ---------------------------------------------------------------------------
# call_tool — graph__query
# ---------------------------------------------------------------------------


async def test_call_tool_query_empty_query_string():
    # MCP library validates required params; an empty-string query bypasses that
    # and triggers our own guard inside the handler.
    server = _build_mcp_server()
    result = await _call_tool(server, "graph__query", {"query": "  "})
    data = json.loads(result[0].text)
    assert "error" in data


async def test_call_tool_query_validation_error():
    from reporting.services.query_validator import ValidationResult

    with patch(
        "reporting.services.mcp_builtins.graph.validate_query",
        new_callable=AsyncMock,
        return_value=ValidationResult(errors=["syntax error"], warnings=[]),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "BAD CYPHER"})
        data = json.loads(result[0].text)
        assert "errors" in data
        assert "syntax error" in data["errors"]


async def test_call_tool_query_success():
    from reporting.services.query_validator import ValidationResult

    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(errors=[], warnings=[]),
        ),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed",
            new_callable=AsyncMock,
            return_value=([{"n": 1}], False),
        ),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (n) RETURN n"})
        data = json.loads(result[0].text)
        assert "results" in data
        assert data["results"][0]["n"] == 1


async def test_call_tool_query_rejects_large_unindexed_plan_with_explain_result():
    from reporting.services.query_validator import ValidationResult

    plan = {
        "operatorType": "ProduceResults@neo4j",
        "args": {"EstimatedRows": 1},
        "children": [
            {
                "operatorType": "VarLengthExpand(All)@neo4j",
                "args": {"EstimatedRows": 265_000, "Details": "(r)-[*..5]-(n)"},
                "children": [
                    {
                        "operatorType": "NodeByLabelScan@neo4j",
                        "args": {"EstimatedRows": 11, "Details": "r:CodeRepository"},
                        "children": [],
                    }
                ],
            }
        ],
    }
    execute = AsyncMock()
    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(plan=plan),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed", execute),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", True),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS", 100_000),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH p=(r)-[*1..5]-(n) RETURN p"})
        data = json.loads(result[0].text)

    assert data["code"] == "query_plan_rejected"
    assert data["plan"] == plan
    assert data["max_estimated_rows"] == 265_000
    assert data["unindexed_operators"] == [
        {"operator_type": "NodeByLabelScan", "details": "r:CodeRepository", "estimated_rows": 11}
    ]
    execute.assert_not_awaited()


async def test_call_tool_query_allows_small_bounded_scan():
    from reporting.services.query_validator import ValidationResult

    plan = {
        "operatorType": "ProduceResults@neo4j",
        "args": {"EstimatedRows": 10},
        "children": [
            {
                "operatorType": "NodeByLabelScan@neo4j",
                "args": {"EstimatedRows": 10, "Details": "c:CVE"},
                "children": [],
            }
        ],
    }
    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(plan=plan),
        ),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed",
            new_callable=AsyncMock,
            return_value=([{"id": "CVE-1"}], False),
        ) as execute,
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", True),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS", 100_000),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (c:CVE) RETURN c.id LIMIT 10"})
        data = json.loads(result[0].text)

    assert data["results"] == [{"id": "CVE-1"}]
    execute.assert_awaited_once()


@pytest.mark.parametrize(
    ("warning", "policy", "rejected"),
    [
        ("The query contains a cartesian product", "reject", True),
        # Sized from the plan under the default policy, and this plan has none.
        ("The query contains a cartesian product", "size", False),
        ("The query contains a cartesian product", "allow", False),
        ("The provided pattern is unbounded, consider adding an upper limit", "size", True),
        ("The provided pattern is unbounded, consider adding an upper limit", "allow", True),
    ],
)
async def test_call_tool_query_rejects_a_performance_warning(warning, policy, rejected):
    from reporting.services.query_validator import ValidationResult

    plan = {"operatorType": "ProduceResults", "args": {"EstimatedRows": 1}, "children": []}
    execute = AsyncMock(return_value=([], ""))
    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(warnings=[warning], performance_warnings=[warning], plan=plan),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed", execute),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", True),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS", policy),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (a), (b) RETURN a, b"})
        data = json.loads(result[0].text)

    assert (data.get("code") == "query_plan_rejected") is rejected
    if rejected:
        assert data["performance_warnings"] == [warning]
        assert data["plan"] == plan
        execute.assert_not_awaited()
    else:
        execute.assert_awaited_once()


def _neo4j_operator(operator_type: str, rows: float, details: str = "", children: list | None = None) -> dict:
    return {
        "operatorType": f"{operator_type}@neo4j",
        "args": {"EstimatedRows": rows, "Details": details},
        "children": children or [],
    }


# Two lookups of one node each, joined: the cheapest cartesian product there is.
_NEO4J_CARTESIAN_OF_LOOKUPS = _neo4j_operator(
    "ProduceResults",
    1,
    children=[
        _neo4j_operator(
            "CartesianProduct",
            1,
            children=[
                _neo4j_operator("NodeIndexSeek", 1, "a:Big(key) WHERE key = 1"),
                _neo4j_operator("NodeIndexSeek", 1, "b:Big(key) WHERE key = 2"),
            ],
        )
    ],
)
# Two scans of 1,000 nodes each: a million rows.
_NEO4J_CARTESIAN_OF_SCANS = _neo4j_operator(
    "CartesianProduct",
    1_000_000,
    children=[_neo4j_operator("NodeByLabelScan", 1_000, "a:A"), _neo4j_operator("NodeByLabelScan", 1_000, "b:B")],
)
# A scan of 50 joined to a lookup: 50 rows.
_NEO4J_CARTESIAN_OF_SCAN_AND_LOOKUP = _neo4j_operator(
    "CartesianProduct",
    50,
    children=[_neo4j_operator("NodeByLabelScan", 50, "a:A"), _neo4j_operator("NodeIndexSeek", 1, "b:Big")],
)


# As Neo4j plans `MATCH (a:A), (b:B) RETURN a, b`: the product's rows reach
# ProduceResults too. Two scans of 50,000 nodes each, under the row limit alone.
_NEO4J_RESULTS_OF_SCANS = _neo4j_operator(
    "ProduceResults",
    2_500_000_000,
    children=[
        _neo4j_operator(
            "CartesianProduct",
            2_500_000_000,
            children=[
                _neo4j_operator("NodeByLabelScan", 50_000, "a:A"),
                _neo4j_operator("NodeByLabelScan", 50_000, "b:B"),
            ],
        )
    ],
)
# A scan of 50,000 joined to a lookup Neo4j estimates at 100 rows: one row per lookup.
_NEO4J_RESULTS_OF_SCAN_AND_LOOKUP = _neo4j_operator(
    "ProduceResults",
    5_000_000,
    children=[
        _neo4j_operator(
            "CartesianProduct",
            5_000_000,
            children=[
                _neo4j_operator("NodeByLabelScan", 50_000, "a:A"),
                _neo4j_operator("NodeIndexSeek", 100, "b:Big(key) WHERE key = 1"),
            ],
        )
    ],
)
# An expansion over the product of two small scans adds rows of its own.
_NEO4J_EXPANSION_OVER_SCANS = _neo4j_operator(
    "ProduceResults",
    5_000_000,
    children=[
        _neo4j_operator(
            "Expand(All)",
            5_000_000,
            "(a)-[:R]->(c)",
            children=[
                _neo4j_operator(
                    "CartesianProduct",
                    2_500,
                    children=[
                        _neo4j_operator("NodeByLabelScan", 50, "a:A"),
                        _neo4j_operator("NodeByLabelScan", 50, "b:B"),
                    ],
                )
            ],
        )
    ],
)


@pytest.mark.parametrize(
    ("plan", "policy", "rejected"),
    [
        (_NEO4J_CARTESIAN_OF_LOOKUPS, "size", False),
        (_NEO4J_CARTESIAN_OF_SCAN_AND_LOOKUP, "size", False),
        (_NEO4J_CARTESIAN_OF_SCANS, "size", True),
        (_NEO4J_CARTESIAN_OF_LOOKUPS, "reject", True),
        (_NEO4J_CARTESIAN_OF_SCANS, "allow", False),
        (_NEO4J_RESULTS_OF_SCANS, "allow", False),
        (_NEO4J_RESULTS_OF_SCANS, "size", True),
        (_NEO4J_RESULTS_OF_SCAN_AND_LOOKUP, "size", False),
        (_NEO4J_EXPANSION_OVER_SCANS, "allow", True),
        (_NEO4J_EXPANSION_OVER_SCANS, "size", True),
    ],
)
async def test_call_tool_query_judges_a_cartesian_product_by_its_policy(plan, policy, rejected):
    from reporting.services import graph_engine
    from reporting.services.query_validator import ValidationResult

    warning = graph_engine.CARTESIAN_PRODUCT_WARNING
    execute = AsyncMock(return_value=([], ""))
    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(warnings=[warning], performance_warnings=[warning], plan=plan),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed", execute),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", True),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS", 100_000),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS", policy),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (a), (b) RETURN a, b"})
        data = json.loads(result[0].text)

    assert (data.get("code") == "query_plan_rejected") is rejected
    if rejected:
        # An expansion is refused by the row limit, not as a product.
        assert bool(data["cartesian_products"]) is (plan is not _NEO4J_EXPANSION_OVER_SCANS)
        execute.assert_not_awaited()
    else:
        execute.assert_awaited_once()
        # The warning is still returned with the results.
        assert data["warnings"] == [warning]


def test_cartesian_product_policy_setting_is_validated(monkeypatch):
    from reporting import settings

    monkeypatch.setenv("MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS", "sometimes")
    with pytest.raises(RuntimeError, match="must be one of: reject, size, allow"):
        settings._cartesian_product_policy_from_env()
    monkeypatch.setenv("MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS", "reject")
    assert settings._cartesian_product_policy_from_env() is settings.CartesianProductPolicy.REJECT


_ARCADEDB_ALL_NODES_PLAN = {
    "operatorType": "ArcadeDB.OpenCypher.Plan",
    "args": {"string-representation": "Execution Plan:\n+ MATCH NODE (n)\n+ PROJECT RETURN n\n"},
    "children": [],
}
_ARCADEDB_LABEL_SCAN_PLAN = {
    "operatorType": "ArcadeDB.OpenCypher.Plan",
    "args": {"string-representation": "Execution Plan:\n+ MATCH NODE (c:`CVE`) [filter: c.x = 1]\n"},
    "children": [],
}


@pytest.mark.parametrize(
    ("plan", "counted", "count", "rejected"),
    [
        (_ARCADEDB_ALL_NODES_PLAN, None, 200_000, True),
        (_ARCADEDB_ALL_NODES_PLAN, None, 50, False),
        (_ARCADEDB_LABEL_SCAN_PLAN, "CVE", 50, False),
        (_ARCADEDB_LABEL_SCAN_PLAN, "CVE", 200_000, True),
    ],
)
async def test_call_tool_query_sizes_an_unestimated_arcadedb_scan_by_counting(plan, counted, count, rejected):
    """ArcadeDB's fallback plans carry no estimates; the scan is as large as what it reads."""
    from reporting.services.query_validator import ValidationResult

    count_nodes = AsyncMock(return_value=count)
    execute = AsyncMock(return_value=([], ""))
    with (
        patch("reporting.services.mcp_builtins.graph.settings.GRAPH_DB_ENGINE", "arcadedb"),
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(plan=plan),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.count_nodes", count_nodes),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.fetch_indexes",
            AsyncMock(return_value=[]),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed", execute),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", True),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS", 100_000),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (n) RETURN n"})
        data = json.loads(result[0].text)

    count_nodes.assert_awaited_once_with(counted)
    assert (data.get("code") == "query_plan_rejected") is rejected
    if rejected:
        assert data["unindexed_operators"][0]["estimated_rows"] == count
        execute.assert_not_awaited()


async def test_call_tool_query_rejects_an_arcadedb_scan_it_cannot_size():
    from reporting.services.query_validator import ValidationResult

    execute = AsyncMock()
    with (
        patch("reporting.services.mcp_builtins.graph.settings.GRAPH_DB_ENGINE", "arcadedb"),
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(plan=_ARCADEDB_ALL_NODES_PLAN),
        ),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.count_nodes",
            AsyncMock(side_effect=RuntimeError("timed out")),
        ),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.fetch_indexes",
            AsyncMock(return_value=[]),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed", execute),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", True),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (n) RETURN n"})
        data = json.loads(result[0].text)

    assert data["code"] == "query_plan_rejected"
    assert data["unindexed_operators"] == [{"operator_type": "AllNodesScan", "details": "n", "estimated_rows": None}]
    execute.assert_not_awaited()


def _arcadedb_text_plan(text: str) -> dict:
    return {"operatorType": "ArcadeDB.OpenCypher.Plan", "args": {"string-representation": text}, "children": []}


_BIG_KEY_INDEX = {
    "name": "big_key",
    "type": "RANGE",
    "entity_type": "NODE",
    "labels_or_types": ["Big"],
    "properties": ["key"],
}


async def _guard_arcadedb(
    text: str,
    query: str,
    *,
    count: int = 150_000,
    infer: bool = True,
    policy: str = "size",
    limit_bounds: bool = False,
):
    """Run graph__query on ArcadeDB with a plan text, a Big label of ``count`` nodes and an index on Big(key)."""
    from reporting.services import graph_engine
    from reporting.services.query_validator import ValidationResult

    plan = _arcadedb_text_plan(text)
    operators = graph_engine.plan_operators(plan, graph_engine.GraphEngine.ARCADEDB)
    warnings = graph_engine.plan_performance_warnings(operators, [])
    count_nodes = AsyncMock(return_value=count)
    execute = AsyncMock(return_value=([], ""))
    with (
        patch("reporting.services.mcp_builtins.graph.settings.GRAPH_DB_ENGINE", "arcadedb"),
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(warnings=warnings, performance_warnings=warnings, plan=plan),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.count_nodes", count_nodes),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.fetch_indexes",
            AsyncMock(return_value=[_BIG_KEY_INDEX]),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed", execute),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", True),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS", 100_000),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS", infer),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS", policy),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS", limit_bounds),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": query})
        data = json.loads(result[0].text)
    return data, count_nodes, execute


async def test_call_tool_query_does_not_read_a_plan_arcadedb_set_aside():
    """`count(n)` is answered from the type's statistics; the scan printed below it never runs."""
    text = (
        "Using Count Push-Down\n\nExecution Plan:\n+ TYPE COUNT OPTIMIZATION (Big)\n\n"
        "Using Cost-Based Query Optimizer (superseded by the count push-down above)\n\n"
        "Physical Plan:\n+ NodeByLabelScan(n:Big) [cost=150000.00, rows=150000]\n"
    )
    data, count_nodes, execute = await _guard_arcadedb(text, "MATCH (n:Big) RETURN count(n)")
    assert "code" not in data
    count_nodes.assert_not_awaited()
    execute.assert_awaited_once()


async def test_call_tool_query_sizes_a_filtered_arcadedb_scan_by_what_it_reads():
    """ArcadeDB's estimate for a filtered scan is what the filter keeps; the scan reads the whole label."""
    text = "Physical Plan:\n+ NodeByLabelScan(n:Big) [filter: n.other = 1] [cost=15000.00, rows=15000]\n"
    data, count_nodes, execute = await _guard_arcadedb(text, "MATCH (n:Big) WHERE n.other = 1 RETURN n")
    assert data["code"] == "query_plan_rejected"
    assert data["unindexed_operators"][0]["estimated_rows"] == 150_000
    count_nodes.assert_awaited_once_with("Big")
    execute.assert_not_awaited()


_FALLBACK_LOOKUP = (
    "Using Traditional Execution (Non-Optimized)\n\nExecution Plan:\n"
    "+ DUMMY ROW (for standalone expressions)\n+ UNWIND [1,2,3] AS k\n+ MATCH NODE (n:Big)\n"
    "+ PROJECT RETURN n.key\n"
)


@pytest.mark.parametrize(
    ("query", "infer", "rejected"),
    [
        ("UNWIND [1, 2, 3] AS k MATCH (n:Big {key: k}) RETURN n.key", True, False),
        ("UNWIND [1, 2, 3] AS k MATCH (n:Big {key: k}) RETURN n.key", False, True),
        ("UNWIND [1, 2, 3] AS k MATCH (n:Big {other: k}) RETURN n.key", True, True),
    ],
)
async def test_call_tool_query_reads_a_fallback_lookup_an_index_answers(query, infer, rejected):
    data, _, execute = await _guard_arcadedb(_FALLBACK_LOOKUP, query, infer=infer)
    assert (data.get("code") == "query_plan_rejected") is rejected
    assert execute.await_count == (0 if rejected else 1)


async def test_call_tool_query_explain_reads_a_fallback_lookup_an_index_answers():
    from reporting.services.query_validator import ValidationResult

    with (
        patch("reporting.services.mcp_builtins.graph.settings.GRAPH_DB_ENGINE", "arcadedb"),
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(plan=_arcadedb_text_plan(_FALLBACK_LOOKUP)),
        ),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.fetch_indexes",
            AsyncMock(return_value=[_BIG_KEY_INDEX]),
        ),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS", True),
    ):
        server = _build_mcp_server()
        result = await _call_tool(
            server, "graph__explain", {"query": "UNWIND [1, 2, 3] AS k MATCH (n:Big {key: k}) RETURN n.key"}
        )
        data = json.loads(result[0].text)

    assert [o["operator_type"] for o in data["operators"]][2] == "NodeIndexSeek"


_LIMITED_SCAN = (
    "Physical Plan:\n+ NodeByLabelScan(n:Big) [cost=150000.00, rows=150000]\n\n"
    "Steps After the Optimized Match:\n+ PROJECT RETURN n\n+ LIMIT 5\n+ FINAL PROJECTION [n]\n"
)


@pytest.mark.parametrize(("limit_bounds", "rejected"), [(False, True), (True, False)])
async def test_call_tool_query_bounds_an_arcadedb_scan_by_its_limit_when_configured(limit_bounds, rejected):
    data, count_nodes, execute = await _guard_arcadedb(
        _LIMITED_SCAN, "MATCH (n:Big) RETURN n LIMIT 5", limit_bounds=limit_bounds
    )
    assert (data.get("code") == "query_plan_rejected") is rejected
    assert execute.await_count == (0 if rejected else 1)
    count_nodes.assert_not_awaited()


async def test_call_tool_query_does_not_bound_a_filtered_arcadedb_scan_by_its_limit():
    text = (
        "Physical Plan:\n+ NodeByLabelScan(n:Big) [filter: n.other = 99] [cost=15000.00, rows=15000]\n\n"
        "Steps After the Optimized Match:\n+ PROJECT RETURN n\n+ LIMIT 5\n"
    )
    data, count_nodes, _ = await _guard_arcadedb(text, "MATCH (n:Big {other: 99}) RETURN n LIMIT 5", limit_bounds=True)
    assert data["code"] == "query_plan_rejected"
    count_nodes.assert_awaited_once_with("Big")


async def test_call_tool_query_leaves_neo4j_limits_to_neo4j():
    """Neo4j's own estimates already account for a LIMIT; the setting changes nothing there."""
    from reporting.services.query_validator import ValidationResult

    plan = {
        "operatorType": "ProduceResults@neo4j",
        "args": {"EstimatedRows": 5},
        "children": [{"operatorType": "NodeByLabelScan@neo4j", "args": {"EstimatedRows": 150_000, "Details": "n:Big"}}],
    }
    execute = AsyncMock(return_value=([], ""))
    with (
        patch("reporting.services.mcp_builtins.graph.settings.GRAPH_DB_ENGINE", "neo4j"),
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(plan=plan),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed", execute),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", True),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS", 100_000),
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS", True),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (n:Big) RETURN n LIMIT 5"})
        data = json.loads(result[0].text)

    assert data["code"] == "query_plan_rejected"
    execute.assert_not_awaited()


async def test_call_tool_query_joins_arcadedb_lookups_whatever_their_estimate():
    """ArcadeDB estimates an equality lookup at a tenth of its type; a lookup still counts as one row."""
    text = (
        "Physical Plan:\n+ CartesianProduct [compact buffer] [cost=112548010.00, rows=225000000]\n"
        "  + NodeIndexSeek(a:Big) [index=big_key, key=1, filter: a.key = 1, cost=1505.00, rows=15000]\n"
        "  + NodeIndexSeek(b:Big) [index=big_key, key=2, filter: b.key = 2, cost=1505.00, rows=15000]\n"
    )
    query = "MATCH (a:Big {key: 1}), (b:Big {key: 2}) RETURN a.key, b.key"
    data, _, execute = await _guard_arcadedb(text, query)
    assert "code" not in data
    execute.assert_awaited_once()
    data, _, execute = await _guard_arcadedb(text, query, policy="reject")
    assert data["code"] == "query_plan_rejected"


async def test_call_tool_query_can_allow_a_risky_plan_by_configuration():
    from reporting.services.query_validator import ValidationResult

    plan = {
        "operatorType": "NodeByLabelScan@neo4j",
        "args": {"EstimatedRows": 500_000, "Details": "n:CVE"},
        "children": [],
    }
    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(plan=plan),
        ),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed",
            new_callable=AsyncMock,
            return_value=([{"count": 500_000}], False),
        ) as execute,
        patch("reporting.services.mcp_builtins.graph.settings.MCP_GRAPH_QUERY_REJECT_UNINDEXED", False),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (n:CVE) RETURN count(n) AS count"})
        data = json.loads(result[0].text)

    assert data["results"] == [{"count": 500_000}]
    execute.assert_awaited_once()


async def test_call_tool_query_execution_error():
    from reporting.services.query_validator import ValidationResult

    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(errors=[], warnings=[]),
        ),
        patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed",
            new_callable=AsyncMock,
            side_effect=RuntimeError("neo4j down"),
        ),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__query", {"query": "MATCH (n) RETURN n"})
        data = json.loads(result[0].text)
        assert "error" in data


# ---------------------------------------------------------------------------
# call_tool — graph__validate_query
# ---------------------------------------------------------------------------


async def test_call_tool_validate_query_valid():
    from reporting.services.query_validator import ValidationResult

    run_query = AsyncMock()
    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(errors=[], warnings=["uses an unindexed scan"]),
        ),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query", run_query),
        patch("reporting.services.mcp_builtins.graph.reporting_neo4j.run_query_streamed", run_query),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__validate_query", {"query": "MATCH (n) RETURN n"})
        data = json.loads(result[0].text)
        assert data["valid"] is True
        assert data["errors"] == []
        assert data["warnings"] == ["uses an unindexed scan"]
    # Validation must never execute the query.
    run_query.assert_not_called()


async def test_call_tool_validate_query_invalid():
    from reporting.services.query_validator import ValidationResult

    with patch(
        "reporting.services.mcp_builtins.graph.validate_query",
        new_callable=AsyncMock,
        return_value=ValidationResult(errors=["Write queries are not allowed"], warnings=[]),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__validate_query", {"query": "CREATE (n) RETURN n"})
        data = json.loads(result[0].text)
        assert data["valid"] is False
        assert "Write queries are not allowed" in data["errors"]


async def test_call_tool_validate_query_empty_query_string():
    server = _build_mcp_server()
    result = await _call_tool(server, "graph__validate_query", {"query": "  "})
    data = json.loads(result[0].text)
    assert "error" in data


# ---------------------------------------------------------------------------
# call_tool — graph__explain
# ---------------------------------------------------------------------------


async def test_call_tool_explain_returns_plan():
    from reporting.services.query_validator import ValidationResult

    plan = {"operatorType": "NodeByLabelScan", "identifiers": ["n"], "children": []}
    with (
        patch(
            "reporting.services.mcp_builtins.graph.validate_query",
            new_callable=AsyncMock,
            return_value=ValidationResult(errors=[], warnings=["unindexed scan"], plan=plan),
        ),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__explain", {"query": "MATCH (n) RETURN n"})
        data = json.loads(result[0].text)
        assert data["plan"] == plan
        assert data["warnings"] == ["unindexed scan"]
        assert data["operators"] == [{"operator_type": "NodeByLabelScan", "details": None, "estimated_rows": None}]


async def test_call_tool_explain_blocks_invalid_query_before_planning():
    from reporting.services.query_validator import ValidationResult

    with patch(
        "reporting.services.mcp_builtins.graph.validate_query",
        new_callable=AsyncMock,
        return_value=ValidationResult(errors=["Write queries are not allowed"], warnings=[]),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__explain", {"query": "CREATE (n) RETURN n"})
        data = json.loads(result[0].text)
        assert "Write queries are not allowed" in data["errors"]
        assert "plan" not in data


async def test_call_tool_explain_empty_query_string():
    server = _build_mcp_server()
    result = await _call_tool(server, "graph__explain", {"query": "  "})
    data = json.loads(result[0].text)
    assert "error" in data


# ---------------------------------------------------------------------------
# call_tool — graph__schema
# ---------------------------------------------------------------------------


async def test_call_tool_schema_success():
    with patch(
        "reporting.services.mcp_builtins.graph.reporting_neo4j.run_query",
        new_callable=AsyncMock,
        side_effect=[
            [{"label": "Person"}],
            [{"type": "KNOWS"}],
            [{"key": "name"}],
            [
                {
                    "name": "person_name",
                    "type": "RANGE",
                    "entityType": "NODE",
                    "labelsOrTypes": ["Person"],
                    "properties": ["name"],
                    "state": "ONLINE",
                }
            ],
        ],
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__schema", {})
        data = json.loads(result[0].text)
        assert data["labels"] == ["Person"]
        assert data["relationship_types"] == ["KNOWS"]
        assert data["property_keys"] == ["name"]
        assert data["indexes"] == [
            {
                "name": "person_name",
                "type": "RANGE",
                "entity_type": "NODE",
                "labels_or_types": ["Person"],
                "properties": ["name"],
                "state": "ONLINE",
            }
        ]


async def test_call_tool_schema_error():
    with patch(
        "reporting.services.mcp_builtins.graph.reporting_neo4j.run_query",
        new_callable=AsyncMock,
        side_effect=RuntimeError("neo4j down"),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "graph__schema", {})
        data = json.loads(result[0].text)
        assert "error" in data


# ---------------------------------------------------------------------------
# call_tool — user-defined tool
# ---------------------------------------------------------------------------


async def test_call_tool_user_defined_not_found():
    get_enabled_tool = AsyncMock(return_value=None)
    with patch(
        "reporting.services.mcp_server.report_store.get_enabled_tool",
        new=get_enabled_tool,
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "unknown__tool", {})
        data = json.loads(result[0].text)
        assert "error" in data
        assert "not found" in data["error"]
    get_enabled_tool.assert_awaited_once_with("unknown", "tool")


async def test_call_tool_user_defined_argument_validation_error():
    # MCP validates input schema before our handler; wrong type → plain text error
    tool = _tool(
        parameters=[
            ToolParamDef(
                name="limit",
                type="integer",
                required=True,
            )
        ]
    )
    get_enabled_tool = AsyncMock(return_value=tool)
    with patch(
        "reporting.services.mcp_server.report_store.get_enabled_tool",
        new=get_enabled_tool,
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "ts1__t1", {"limit": "not-an-int"})
        assert len(result) == 1
        assert "integer" in result[0].text or "validation" in result[0].text.lower()
    get_enabled_tool.assert_awaited_once_with("ts1", "t1")


async def test_call_tool_user_defined_success():
    tool = _tool()
    get_enabled_tool = AsyncMock(return_value=tool)
    with (
        patch(
            "reporting.services.mcp_server.report_store.get_enabled_tool",
            new=get_enabled_tool,
        ),
        patch(
            "reporting.services.mcp_server.reporting_neo4j.run_query_streamed",
            new_callable=AsyncMock,
            return_value=([{"n": "value"}], False),
        ) as run_query,
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "ts1__t1", {})
        data = json.loads(result[0].text)
        assert data[0]["n"] == "value"
    get_enabled_tool.assert_awaited_once_with("ts1", "t1")
    assert run_query.await_args.args[:2] == (tool.cypher, {})


async def test_call_tool_user_defined_coerces_decimal_parameter_defaults():
    tool = _tool(
        parameters=[
            ToolParamDef(name="limit", type="integer", required=False, default=Decimal("10")),
            ToolParamDef(name="threshold", type="float", required=False, default=Decimal("2.5")),
        ],
        cypher="MATCH (n) RETURN n LIMIT $limit",
    )
    get_enabled_tool = AsyncMock(return_value=tool)
    with (
        patch(
            "reporting.services.mcp_server.report_store.get_enabled_tool",
            new=get_enabled_tool,
        ),
        patch(
            "reporting.services.mcp_server.reporting_neo4j.run_query_streamed",
            new_callable=AsyncMock,
            return_value=([{"n": "value"}], False),
        ) as run_query,
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "ts1__t1", {})
        data = json.loads(result[0].text)
        assert data[0]["n"] == "value"
    get_enabled_tool.assert_awaited_once_with("ts1", "t1")
    assert run_query.await_args.args[:2] == (tool.cypher, {"limit": 10, "threshold": 2.5})


async def test_call_tool_user_defined_execution_error():
    tool = _tool()
    get_enabled_tool = AsyncMock(return_value=tool)
    with (
        patch(
            "reporting.services.mcp_server.report_store.get_enabled_tool",
            new=get_enabled_tool,
        ),
        patch(
            "reporting.services.mcp_server.reporting_neo4j.run_query_streamed",
            new_callable=AsyncMock,
            side_effect=RuntimeError("db error"),
        ),
    ):
        server = _build_mcp_server()
        result = await _call_tool(server, "ts1__t1", {})
        data = json.loads(result[0].text)
        assert "error" in data
    get_enabled_tool.assert_awaited_once_with("ts1", "t1")


# ---------------------------------------------------------------------------
# prompts — user-defined skills
# ---------------------------------------------------------------------------


async def test_list_prompts_includes_user_defined_skill():
    skill = _skill(
        parameters=[
            ToolParamDef(name="topic", type="string", required=True),
            ToolParamDef(name="count", type="integer", required=False, default=3),
        ]
    )
    with patch(
        "reporting.services.mcp_server.report_store.list_enabled_skills",
        new_callable=AsyncMock,
        return_value=[skill],
    ):
        server = _build_mcp_server()
        prompts = await _list_prompts(server)

    prompt = next(p for p in prompts if p.name == "prompts__summarize")
    assert prompt.title == "Summarize"
    assert [arg.name for arg in prompt.arguments] == ["topic", "count"]
    assert [arg.required for arg in prompt.arguments] == [True, False]


async def test_list_prompts_requires_render_permission():
    with patch(
        "reporting.services.mcp_server.report_store.list_enabled_skills",
        new_callable=AsyncMock,
        return_value=[_skill()],
    ):
        server = _build_mcp_server()
        prompts = await _list_prompts(server, permissions=frozenset())

    assert prompts == []


async def test_get_prompt_renders_skill_template():
    skill = _skill(
        parameters=[
            ToolParamDef(name="topic", type="string", required=True),
            ToolParamDef(name="count", type="integer", required=False, default=3),
        ]
    )
    get_enabled_skill = AsyncMock(return_value=skill)
    with patch(
        "reporting.services.mcp_server.report_store.get_enabled_skill",
        new=get_enabled_skill,
    ):
        server = _build_mcp_server()
        result = await _get_prompt(server, "prompts__summarize", {"topic": "alerts", "count": "2"})

    assert result.description == "A test skill"
    assert result.messages[0].content.text == "Summarize alerts in 2 bullets."
    get_enabled_skill.assert_awaited_once_with("prompts", "summarize")


async def test_get_prompt_reports_render_errors():
    skill = _skill(parameters=[ToolParamDef(name="topic", type="string", required=True)])
    get_enabled_skill = AsyncMock(return_value=skill)
    with patch(
        "reporting.services.mcp_server.report_store.get_enabled_skill",
        new=get_enabled_skill,
    ):
        server = _build_mcp_server()
        result = await _get_prompt(server, "prompts__summarize", {})

    data = json.loads(result.messages[0].content.text)
    assert "Required parameter 'topic' is missing" in data["errors"]
    get_enabled_skill.assert_awaited_once_with("prompts", "summarize")


# ---------------------------------------------------------------------------
# _build_oauth_metadata
# ---------------------------------------------------------------------------


async def test_build_oauth_metadata_returns_none_when_not_configured():
    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_TOKEN_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(mcp_module.settings, "MCP_RESOURCE_URL", ""),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", ""),
        patch(
            "reporting.services.mcp_server._fetch_oidc_discovery",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        assert await _build_oauth_metadata() is None


async def test_build_oauth_metadata_uses_mcp_resource_url_as_issuer():
    """RFC 8414: issuer must equal the URL from which the document is served."""
    discovery_doc = {
        "authorization_endpoint": "https://idp.example.com/authorize",
        "token_endpoint": "https://idp.example.com/token",
    }
    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_TOKEN_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", "https://idp.example.com/o/seizu"),
        patch.object(mcp_module.settings, "OIDC_INTERNAL_AUTHORITY", ""),
        patch.object(mcp_module.settings, "OIDC_SCOPE", "openid email"),
        patch(
            "reporting.services.mcp_server._fetch_oidc_discovery",
            new_callable=AsyncMock,
            return_value=discovery_doc,
        ),
    ):
        result = await _build_oauth_metadata()
        assert result is not None
        assert result["issuer"] == "https://seizu.example.com/api/v1/mcp"
        assert result["authorization_endpoint"] == "https://idp.example.com/authorize"
        assert result["token_endpoint"] == "https://idp.example.com/token"
        assert "S256" in result["code_challenge_methods_supported"]


async def test_build_oauth_metadata_mcp_oauth_issuer_overrides_resource_url():
    """MCP_OAUTH_ISSUER overrides issuer for RFC 8414-compliant IdPs."""
    with (
        patch.object(
            mcp_module.settings,
            "MCP_OAUTH_AUTHORIZATION_ENDPOINT",
            "https://idp.example.com/authorize",
        ),
        patch.object(
            mcp_module.settings,
            "MCP_OAUTH_TOKEN_ENDPOINT",
            "https://idp.example.com/token",
        ),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", "https://idp.example.com"),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", ""),
        patch.object(mcp_module.settings, "OIDC_SCOPE", "openid email"),
    ):
        result = await _build_oauth_metadata()
        assert result is not None
        assert result["issuer"] == "https://idp.example.com"


async def test_build_oauth_metadata_derives_endpoints_from_oidc_authority():
    discovery_doc = {
        "authorization_endpoint": "https://idp.example.com/authorize",
        "token_endpoint": "https://idp.example.com/token",
    }
    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_TOKEN_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", "https://idp.example.com"),
        patch.object(mcp_module.settings, "OIDC_INTERNAL_AUTHORITY", ""),
        patch.object(mcp_module.settings, "OIDC_SCOPE", "openid email"),
        patch(
            "reporting.services.mcp_server._fetch_oidc_discovery",
            new_callable=AsyncMock,
            return_value=discovery_doc,
        ),
    ):
        result = await _build_oauth_metadata()
        assert result is not None
        assert result["authorization_endpoint"] == "https://idp.example.com/authorize"
        assert result["token_endpoint"] == "https://idp.example.com/token"


async def test_build_oauth_metadata_rewrites_internal_urls_to_external():
    """Endpoints discovered via an internal authority have their origin rewritten."""
    discovery_doc = {
        "authorization_endpoint": "http://internal-idp:9000/application/o/authorize/",
        "token_endpoint": "http://internal-idp:9000/application/o/token/",
    }
    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_TOKEN_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "http://localhost:8080/api/v1/mcp",
        ),
        patch.object(
            mcp_module.settings,
            "OIDC_AUTHORITY",
            "http://localhost:9000/application/o/seizu",
        ),
        patch.object(
            mcp_module.settings,
            "OIDC_INTERNAL_AUTHORITY",
            "http://internal-idp:9000/application/o/seizu",
        ),
        patch.object(mcp_module.settings, "OIDC_SCOPE", "openid email"),
        patch(
            "reporting.services.mcp_server._fetch_oidc_discovery",
            new_callable=AsyncMock,
            return_value=discovery_doc,
        ),
    ):
        result = await _build_oauth_metadata()
        assert result is not None
        assert result["authorization_endpoint"] == "http://localhost:9000/application/o/authorize/"
        assert result["token_endpoint"] == "http://localhost:9000/application/o/token/"


async def test_build_oauth_metadata_returns_none_when_discovery_fails():
    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_TOKEN_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", "https://idp.example.com"),
        patch.object(mcp_module.settings, "OIDC_INTERNAL_AUTHORITY", ""),
        patch(
            "reporting.services.mcp_server._fetch_oidc_discovery",
            new_callable=AsyncMock,
            return_value=None,
        ),
    ):
        assert await _build_oauth_metadata() is None


async def test_build_oauth_metadata_includes_jwks_uri_from_discovery():
    discovery_doc = {
        "authorization_endpoint": "https://idp.example.com/authorize",
        "token_endpoint": "https://idp.example.com/token",
        "jwks_uri": "https://idp.example.com/jwks",
    }
    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_TOKEN_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", "https://idp.example.com"),
        patch.object(mcp_module.settings, "OIDC_INTERNAL_AUTHORITY", ""),
        patch.object(mcp_module.settings, "OIDC_SCOPE", "openid email"),
        patch(
            "reporting.services.mcp_server._fetch_oidc_discovery",
            new_callable=AsyncMock,
            return_value=discovery_doc,
        ),
    ):
        result = await _build_oauth_metadata()
        assert result is not None
        assert result["jwks_uri"] == "https://idp.example.com/jwks"


# ---------------------------------------------------------------------------
# _MCPAuthMiddleware
# ---------------------------------------------------------------------------


async def test_auth_middleware_passes_through_when_auth_disabled():
    from reporting.authnz import CurrentUser
    from reporting.schema.report_config import User
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    dev_user = CurrentUser(
        user=User(
            user_id="dev",
            sub="dev@example.com",
            iss="dev",
            email="dev@example.com",
            display_name=None,
            created_at=_NOW,
            last_login=_NOW,
        ),
        jwt_claims={},
        permissions=ALL_PERMISSIONS,
    )

    with (
        patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", False),
        patch.object(mcp_module, "_build_dev_current_user", AsyncMock(return_value=dev_user)),
    ):
        scope = {"type": "http", "path": "/mcp"}
        await middleware(scope, AsyncMock(), AsyncMock())

    inner.assert_called_once()


async def test_auth_middleware_passes_well_known_unauthenticated():
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    with patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True):
        scope = {
            "type": "http",
            "path": "/.well-known/oauth-authorization-server",
            "headers": [],
        }
        await middleware(scope, AsyncMock(), AsyncMock())

    inner.assert_called_once()


async def test_auth_middleware_returns_401_when_no_token():
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    with patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True):
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/mcp",
            "headers": [],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": b""})
        sent = []

        async def capture_send(message):
            sent.append(message)

        await middleware(scope, receive, capture_send)

    status_messages = [m for m in sent if m.get("type") == "http.response.start"]
    assert any(m.get("status") == 401 for m in status_messages)


async def test_auth_middleware_passes_protected_resource_unauthenticated():
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    with patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True):
        scope = {
            "type": "http",
            "path": "/.well-known/oauth-protected-resource",
            "headers": [],
        }
        await middleware(scope, AsyncMock(), AsyncMock())

    inner.assert_called_once()


@pytest.mark.parametrize(
    "path",
    [
        # in-path form (served under MCP prefix)
        "/api/v1/mcp/.well-known/oauth-authorization-server",
        # origin-based form (MCP client derives from server URL origin)
        "/.well-known/oauth-authorization-server",
        # RFC 8414 path-suffix form
        "/.well-known/oauth-authorization-server/api/v1/mcp",
    ],
)
async def test_auth_middleware_passes_all_well_known_auth_server_forms(path: str):
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    with patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True):
        scope = {"type": "http", "path": path, "headers": []}
        await middleware(scope, AsyncMock(), AsyncMock())

    inner.assert_called_once()


async def test_auth_middleware_401_includes_resource_metadata_when_oauth_configured():
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    with (
        patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True),
        patch.object(
            mcp_module.settings,
            "OIDC_AUTHORITY",
            "https://idp.example.com",
        ),
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
    ):
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/mcp",
            "headers": [],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": b""})
        sent = []

        async def capture_send(message):
            sent.append(message)

        await middleware(scope, receive, capture_send)

    start = next(m for m in sent if m.get("type") == "http.response.start")
    assert start["status"] == 401
    headers = dict(start["headers"])
    www_auth = headers[b"www-authenticate"].decode()
    expected_metadata_url = "https://seizu.example.com/api/v1/mcp/.well-known/oauth-protected-resource"
    assert f'resource_metadata="{expected_metadata_url}"' in www_auth


async def test_auth_middleware_401_plain_bearer_when_oauth_not_configured():
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    with (
        patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True),
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", ""),
        patch.object(mcp_module.settings, "MCP_RESOURCE_URL", ""),
    ):
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/mcp",
            "headers": [],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": b""})
        sent = []

        async def capture_send(message):
            sent.append(message)

        await middleware(scope, receive, capture_send)

    start = next(m for m in sent if m.get("type") == "http.response.start")
    assert start["status"] == 401
    headers = dict(start["headers"])
    www_auth = headers[b"www-authenticate"].decode()
    assert www_auth == "Bearer"


async def test_auth_middleware_returns_401_on_bad_jwt_claims():
    """Malformed JWT claims (KeyError) must return 401, not 500."""
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    async def _bad_user(_payload):
        raise KeyError("email")

    with (
        patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True),
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_RESOURCE_URL", ""),
        patch.object(mcp_module.settings, "JWKS_URL", "https://idp.example.com/jwks"),
        patch(
            "reporting.services.mcp_server.validate_bearer_token",
            new=AsyncMock(return_value={"sub": "u1"}),
        ),
        patch(
            "reporting.services.mcp_server._build_current_user_from_jwt",
            side_effect=_bad_user,
        ),
    ):
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "scheme": "https",
            "headers": [
                (b"host", b"seizu.example.com"),
                (b"authorization", b"Bearer validtoken"),
            ],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": b""})
        sent = []

        async def capture_send(message):
            sent.append(message)

        await middleware(scope, receive, capture_send)

    start = next(m for m in sent if m.get("type") == "http.response.start")
    assert start["status"] == 401


async def test_auth_middleware_passes_non_http_scope():
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)

    scope = {"type": "lifespan"}
    await middleware(scope, AsyncMock(), AsyncMock())

    inner.assert_called_once()


async def test_build_dev_current_user_uses_configured_identity():
    from reporting.services.mcp_server import _build_dev_current_user

    user = User(
        user_id="dev-user",
        sub="developer@example.com",
        iss="dev",
        email="developer@example.com",
        display_name=None,
        created_at=_NOW,
        last_login=_NOW,
    )
    with (
        patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_AUTH_USER_EMAIL", "developer@example.com"),
        patch.object(
            mcp_module.report_store,
            "get_or_create_user",
            new=AsyncMock(return_value=user),
        ) as get_user,
    ):
        current_user = await _build_dev_current_user()

    assert current_user.user == user
    assert current_user.permissions == ALL_PERMISSIONS
    get_user.assert_awaited_once_with(
        sub="developer@example.com",
        iss="dev",
        email="developer@example.com",
        display_name=None,
        preferred_username=None,
    )


async def test_build_current_user_from_jwt_resolves_profile_and_permissions():
    from reporting.services.mcp_server import _build_current_user_from_jwt

    user = User(
        user_id="user-1",
        sub="subject-1",
        iss="https://issuer.example.com",
        email="user@example.com",
        display_name="User One",
        preferred_username="user1",
        created_at=_NOW,
        last_login=_NOW,
    )
    permissions = frozenset({"chat:use"})
    with (
        patch.object(mcp_module.report_store, "get_or_create_user", new=AsyncMock(return_value=user)) as get_user,
        patch(
            "reporting.authnz.permissions.resolve_permissions",
            new=AsyncMock(return_value=permissions),
        ),
    ):
        current_user = await _build_current_user_from_jwt(
            {
                "sub": "subject-1",
                "iss": "https://issuer.example.com",
                "email": "user@example.com",
                "preferred_username": "user1",
                "name": "User One",
                "iat": 1_700_000_000,
                "exp": 1_700_003_600,
            }
        )

    assert current_user.user == user
    assert current_user.permissions == permissions
    assert current_user.jwt_claims["token_iat"] is not None
    assert current_user.jwt_claims["token_exp"] is not None
    get_user.assert_awaited_once_with(
        sub="subject-1",
        iss="https://issuer.example.com",
        email="user@example.com",
        display_name="User One",
        preferred_username="user1",
        role=None,
    )


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"iss": "issuer"}, "sub"),
        ({"sub": "subject"}, "iss"),
        ({"sub": "subject", "iss": "issuer", "email": 123}, "email"),
        ({"sub": "subject", "iss": "issuer", "preferred_username": 123}, "preferred_username"),
    ],
)
async def test_build_current_user_from_jwt_rejects_invalid_identity_claims(payload, message):
    from reporting.services.mcp_server import _build_current_user_from_jwt

    with pytest.raises(ValueError, match=message):
        await _build_current_user_from_jwt(payload)


@pytest.mark.parametrize(
    ("authorization", "token_error"),
    [
        (b"Basic abc", None),
        (b"Bearer invalid", mcp_module.jwt.InvalidTokenError("bad token")),
    ],
)
async def test_auth_middleware_rejects_invalid_authorization(authorization, token_error):
    from reporting.services.mcp_server import _MCPAuthMiddleware

    inner = AsyncMock()
    middleware = _MCPAuthMiddleware(inner)
    validate = AsyncMock(side_effect=token_error) if token_error else AsyncMock()
    with (
        patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True),
        patch.object(mcp_module, "validate_bearer_token", validate),
    ):
        sent = []

        async def capture_send(message):
            sent.append(message)

        await middleware(
            {
                "type": "http",
                "method": "POST",
                "path": "/mcp",
                "headers": [(b"authorization", authorization)],
                "query_string": b"",
            },
            AsyncMock(return_value={"type": "http.request", "body": b""}),
            capture_send,
        )

    inner.assert_not_called()
    assert next(message for message in sent if message["type"] == "http.response.start")["status"] == 401


@pytest.mark.parametrize(
    ("headers", "expected_session_source"),
    [
        ([(b"authorization", b"Bearer valid"), (b"mcp-session-id", b"session-1")], "session-1"),
        ([(b"authorization", b"Bearer valid")], "user-1"),
    ],
)
async def test_auth_middleware_sets_authenticated_context(headers, expected_session_source):
    from reporting.authnz import CurrentUser
    from reporting.services.action_confirmations import bearer_session_key
    from reporting.services.mcp_server import _MCPAuthMiddleware

    user = User(
        user_id="user-1",
        sub="subject",
        iss="issuer",
        email="user@example.com",
        display_name=None,
        created_at=_NOW,
        last_login=_NOW,
    )
    current_user = CurrentUser(user=user, jwt_claims={}, permissions=frozenset({"chat:use"}))
    captured = {}

    async def inner(scope, receive, send):
        captured["permissions"] = mcp_module._mcp_permissions.get()
        captured["user"] = mcp_module._mcp_current_user.get()
        captured["session"] = mcp_module._mcp_session_key.get()

    middleware = _MCPAuthMiddleware(inner)
    with (
        patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", True),
        patch.object(mcp_module, "validate_bearer_token", new=AsyncMock(return_value={"sub": "subject"})),
        patch.object(mcp_module, "_build_current_user_from_jwt", new=AsyncMock(return_value=current_user)),
    ):
        await middleware(
            {"type": "http", "method": "POST", "path": "/mcp", "headers": headers},
            AsyncMock(),
            AsyncMock(),
        )

    assert captured == {
        "permissions": frozenset({"chat:use"}),
        "user": current_user,
        "session": bearer_session_key(expected_session_source),
    }


# ---------------------------------------------------------------------------
# _build_protected_resource_metadata
# ---------------------------------------------------------------------------


def test_build_protected_resource_metadata_returns_none_when_not_configured():
    from reporting.services.mcp_server import _build_protected_resource_metadata

    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", ""),
        patch.object(mcp_module.settings, "MCP_RESOURCE_URL", ""),
    ):
        assert _build_protected_resource_metadata() is None


def test_build_protected_resource_metadata_returns_none_when_resource_url_missing():
    from reporting.services.mcp_server import _build_protected_resource_metadata

    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", "https://idp.example.com"),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", ""),
        patch.object(mcp_module.settings, "MCP_RESOURCE_URL", ""),
    ):
        assert _build_protected_resource_metadata() is None


def test_build_protected_resource_metadata_uses_explicit_issuer():
    from reporting.services.mcp_server import _build_protected_resource_metadata

    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", "https://idp.example.com"),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
    ):
        result = _build_protected_resource_metadata()
        assert result is not None
        assert result["resource"] == "https://seizu.example.com/api/v1/mcp"
        assert result["authorization_servers"] == ["https://idp.example.com"]


def test_build_protected_resource_metadata_points_to_mcp_server_when_no_explicit_issuer():
    # When MCP_OAUTH_ISSUER is not set, authorization_servers always points to
    # our own MCP server so MCP clients discover our RFC 8414 endpoint rather
    # than an IdP that may not support it (e.g. Authentik).
    from reporting.services.mcp_server import _build_protected_resource_metadata

    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", "https://idp.example.com"),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
    ):
        result = _build_protected_resource_metadata()
        assert result is not None
        assert result["authorization_servers"] == ["https://seizu.example.com/api/v1/mcp"]


# ---------------------------------------------------------------------------
# _MCPDispatcher URL form tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        # in-path form
        "/api/v1/mcp/.well-known/oauth-authorization-server",
        # origin-based form
        "/.well-known/oauth-authorization-server",
        # RFC 8414 path-suffix form
        "/.well-known/oauth-authorization-server/api/v1/mcp",
    ],
)
async def test_dispatcher_serves_oauth_metadata_for_all_url_forms(path: str):
    from reporting.services.mcp_server import _MCPDispatcher

    inner = AsyncMock()
    dispatcher = _MCPDispatcher(inner)

    with (
        patch(
            "reporting.services.mcp_server._build_oauth_metadata",
            new=AsyncMock(
                return_value={
                    "issuer": "http://localhost:8080/api/v1/mcp",
                    "authorization_endpoint": "http://idp.example.com/authorize",
                    "token_endpoint": "http://idp.example.com/token",
                }
            ),
        ),
    ):
        sent = []

        async def capture_send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": b""})
        await dispatcher(scope, receive, capture_send)

    # Should have sent a response (not forwarded to inner MCP app)
    inner.assert_not_called()
    start_messages = [m for m in sent if m.get("type") == "http.response.start"]
    assert any(m.get("status") == 200 for m in start_messages)


# ---------------------------------------------------------------------------
# _build_oauth_metadata — registration_endpoint
# ---------------------------------------------------------------------------


async def test_build_oauth_metadata_includes_registration_endpoint_from_resource_url():
    """Built-in DCR endpoint is derived from MCP_RESOURCE_URL when OIDC_CLIENT_ID is set."""
    discovery_doc = {
        "authorization_endpoint": "https://idp.example.com/authorize",
        "token_endpoint": "https://idp.example.com/token",
    }
    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_TOKEN_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_REGISTRATION_ENDPOINT", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", "https://idp.example.com"),
        patch.object(mcp_module.settings, "OIDC_CLIENT_ID", "my-client-id"),
        patch.object(mcp_module.settings, "OIDC_INTERNAL_AUTHORITY", ""),
        patch.object(mcp_module.settings, "OIDC_SCOPE", "openid email"),
        patch(
            "reporting.services.mcp_server._fetch_oidc_discovery",
            new_callable=AsyncMock,
            return_value=discovery_doc,
        ),
    ):
        result = await _build_oauth_metadata()
        assert result is not None
        assert result["registration_endpoint"] == (
            "https://seizu.example.com/api/v1/mcp/.well-known/oauth-registration"
        )


async def test_build_oauth_metadata_uses_explicit_registration_endpoint():
    """MCP_OAUTH_REGISTRATION_ENDPOINT overrides the built-in derived endpoint."""
    with (
        patch.object(
            mcp_module.settings,
            "MCP_OAUTH_AUTHORIZATION_ENDPOINT",
            "https://idp.example.com/authorize",
        ),
        patch.object(
            mcp_module.settings,
            "MCP_OAUTH_TOKEN_ENDPOINT",
            "https://idp.example.com/token",
        ),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", "https://idp.example.com"),
        patch.object(
            mcp_module.settings,
            "MCP_OAUTH_REGISTRATION_ENDPOINT",
            "https://idp.example.com/register",
        ),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
        patch.object(mcp_module.settings, "OIDC_CLIENT_ID", "my-client-id"),
        patch.object(mcp_module.settings, "OIDC_SCOPE", "openid email"),
    ):
        result = await _build_oauth_metadata()
        assert result is not None
        assert result["registration_endpoint"] == "https://idp.example.com/register"


async def test_build_oauth_metadata_omits_registration_endpoint_when_no_client_id():
    """No registration_endpoint when OIDC_CLIENT_ID is empty and no explicit override."""
    discovery_doc = {
        "authorization_endpoint": "https://idp.example.com/authorize",
        "token_endpoint": "https://idp.example.com/token",
    }
    with (
        patch.object(mcp_module.settings, "MCP_OAUTH_AUTHORIZATION_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_TOKEN_ENDPOINT", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_ISSUER", ""),
        patch.object(mcp_module.settings, "MCP_OAUTH_REGISTRATION_ENDPOINT", ""),
        patch.object(
            mcp_module.settings,
            "MCP_RESOURCE_URL",
            "https://seizu.example.com/api/v1/mcp",
        ),
        patch.object(mcp_module.settings, "OIDC_AUTHORITY", "https://idp.example.com"),
        patch.object(mcp_module.settings, "OIDC_CLIENT_ID", ""),
        patch.object(mcp_module.settings, "OIDC_INTERNAL_AUTHORITY", ""),
        patch.object(mcp_module.settings, "OIDC_SCOPE", "openid email"),
        patch(
            "reporting.services.mcp_server._fetch_oidc_discovery",
            new_callable=AsyncMock,
            return_value=discovery_doc,
        ),
    ):
        result = await _build_oauth_metadata()
        assert result is not None
        assert "registration_endpoint" not in result


# ---------------------------------------------------------------------------
# _oauth_registration_handler
# ---------------------------------------------------------------------------


async def test_registration_handler_returns_client_id_and_echoes_redirect_uris():
    from starlette.requests import Request

    req_body = json.dumps({"redirect_uris": ["http://localhost:3000/auth/callback"]}).encode()
    with patch.object(mcp_module.settings, "OIDC_CLIENT_ID", "test-client-id"):
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/.well-known/oauth-registration",
            "headers": [(b"content-type", b"application/json")],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": req_body, "more_body": False})
        sent = []

        async def capture_send(message):
            sent.append(message)

        request = Request(scope, receive)
        response = await _oauth_registration_handler(request)
        await response(scope, receive, capture_send)

    start = next(m for m in sent if m.get("type") == "http.response.start")
    assert start["status"] == 201
    body_parts = [m["body"] for m in sent if m.get("type") == "http.response.body"]
    body = json.loads(b"".join(body_parts))
    assert body["client_id"] == "test-client-id"
    assert body["redirect_uris"] == ["http://localhost:3000/auth/callback"]
    assert body["token_endpoint_auth_method"] == "none"


async def test_registration_handler_empty_body_returns_empty_redirect_uris():
    from starlette.requests import Request

    with patch.object(mcp_module.settings, "OIDC_CLIENT_ID", "test-client-id"):
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/.well-known/oauth-registration",
            "headers": [(b"content-type", b"application/json")],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": b"{}", "more_body": False})
        sent = []

        async def capture_send(message):
            sent.append(message)

        request = Request(scope, receive)
        response = await _oauth_registration_handler(request)
        await response(scope, receive, capture_send)

    start = next(m for m in sent if m.get("type") == "http.response.start")
    assert start["status"] == 201
    body_parts = [m["body"] for m in sent if m.get("type") == "http.response.body"]
    body = json.loads(b"".join(body_parts))
    assert body["redirect_uris"] == []


async def test_registration_handler_returns_400_when_no_client_id():
    from starlette.requests import Request

    with patch.object(mcp_module.settings, "OIDC_CLIENT_ID", ""):
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/.well-known/oauth-registration",
            "headers": [],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": b"{}", "more_body": False})
        sent = []

        async def capture_send(message):
            sent.append(message)

        request = Request(scope, receive)
        response = await _oauth_registration_handler(request)
        await response(scope, receive, capture_send)

    start = next(m for m in sent if m.get("type") == "http.response.start")
    assert start["status"] == 400


async def test_registration_handler_returns_405_for_get():
    from starlette.requests import Request

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/.well-known/oauth-registration",
        "headers": [],
        "query_string": b"",
    }
    receive = AsyncMock(return_value={"type": "http.request", "body": b""})
    sent = []

    async def capture_send(message):
        sent.append(message)

    request = Request(scope, receive)
    response = await _oauth_registration_handler(request)
    await response(scope, receive, capture_send)

    start = next(m for m in sent if m.get("type") == "http.response.start")
    assert start["status"] == 405


# ---------------------------------------------------------------------------
# _MCPDispatcher — registration endpoint routing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/mcp/.well-known/oauth-registration",
        "/.well-known/oauth-registration",
    ],
)
async def test_dispatcher_routes_registration_endpoint(path: str):
    from reporting.services.mcp_server import _MCPDispatcher

    inner = AsyncMock()
    dispatcher = _MCPDispatcher(inner)

    with patch.object(mcp_module.settings, "OIDC_CLIENT_ID", "test-client"):
        sent = []

        async def capture_send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "method": "POST",
            "path": path,
            "headers": [],
            "query_string": b"",
        }
        receive = AsyncMock(return_value={"type": "http.request", "body": b"{}", "more_body": False})
        await dispatcher(scope, receive, capture_send)

    inner.assert_not_called()
    start_messages = [m for m in sent if m.get("type") == "http.response.start"]
    assert any(m.get("status") == 201 for m in start_messages)


# ---------------------------------------------------------------------------
# Streamable HTTP transport — both protocol eras over the real ASGI app
# ---------------------------------------------------------------------------

# The 2026-07-28 revision drops the initialize handshake: every request carries
# its own protocol version and client capabilities in ``params._meta``, plus
# ``MCP-Method`` (and ``MCP-Name`` for named calls) as headers the server checks
# against the body. A 2025-era client sends none of that. Both must reach the
# same handlers.
_MODERN_VERSION = "2026-07-28"
_MODERN_META = {
    "io.modelcontextprotocol/protocolVersion": _MODERN_VERSION,
    "io.modelcontextprotocol/clientCapabilities": {},
}


@contextlib.asynccontextmanager
async def _mcp_http_client():
    """Serve ``get_mcp_app()`` over ASGI with auth disabled, as dev mode does."""
    from reporting.services.mcp_server import get_mcp_app

    session_manager, asgi_app = get_mcp_app()
    dev_user = User(
        user_id="u1",
        sub="testuser",
        iss="dev",
        email="testuser",
        display_name=None,
        created_at=_NOW,
        last_login=_NOW,
    )
    with (
        patch.object(mcp_module.settings, "DEVELOPMENT_ONLY_REQUIRE_AUTH", False),
        patch.object(mcp_module.report_store, "get_or_create_user", new_callable=AsyncMock, return_value=dev_user),
    ):
        async with session_manager.run():
            transport = httpx.ASGITransport(app=asgi_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                yield client


async def test_streamable_http_serves_legacy_client():
    """A 2025-era client still gets a handshake and a tool listing."""
    async with _mcp_http_client() as client:
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
        init = await client.post(
            "/api/v1/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            },
        )
        assert init.json()["result"]["protocolVersion"] == "2025-06-18"

        listed = await client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )

    tools = listed.json()["result"]["tools"]
    assert "graph__schema" in {tool["name"] for tool in tools}
    # The wire form stays camelCase even though the SDK's Python attribute is
    # now ``input_schema``.
    assert all("inputSchema" in tool for tool in tools)


async def test_streamable_http_serves_2026_client_without_handshake():
    """A 2026-07-28 client lists and calls tools with no initialize at all."""
    async with _mcp_http_client() as client:
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": _MODERN_VERSION}
        listed = await client.post(
            "/api/v1/mcp",
            headers={**headers, "MCP-Method": "tools/list"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": _MODERN_META}},
        )

        with patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.fetch_graph_schema",
            new_callable=AsyncMock,
            return_value={"labels": ["CVE"], "relationship_types": [], "property_keys": [], "indexes": []},
        ):
            called = await client.post(
                "/api/v1/mcp",
                headers={**headers, "MCP-Method": "tools/call", "MCP-Name": "graph__schema"},
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "graph__schema", "arguments": {}, "_meta": _MODERN_META},
                },
            )

    assert "graph__schema" in {tool["name"] for tool in listed.json()["result"]["tools"]}
    result = called.json()["result"]
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"])["labels"] == ["CVE"]


# ---------------------------------------------------------------------------
# Invalid arguments over the wire, in both protocol eras
# ---------------------------------------------------------------------------
#
# MCP 1.x validated arguments against the advertised inputSchema inside the
# SDK's call_tool wrapper. The 2.x callbacks do not, so these assert the
# replacement in the runtime is actually reached over the transport -- and that
# a rejection arrives as a readable tool result rather than a JSON-RPC error.


async def test_invalid_arguments_are_rejected_for_a_legacy_client():
    async with _mcp_http_client() as client:
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
        with patch(
            "reporting.services.mcp_builtins.reports.report_store.pin_report",
            new_callable=AsyncMock,
        ) as pin:
            resp = await client.post(
                "/api/v1/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    # "false" is a string; the schema says boolean.
                    "params": {"name": "reports__pin", "arguments": {"report_id": "r1", "pinned": "false"}},
                },
            )

    body = resp.json()
    assert "error" not in body, "a refused call must be a result, not a JSON-RPC protocol error"
    # ...but still flagged as a failed call, the way the 1.x SDK reported it.
    assert body["result"]["isError"] is True
    assert "Input validation error" in json.loads(body["result"]["content"][0]["text"])["error"]
    pin.assert_not_awaited()


async def test_invalid_arguments_are_rejected_for_a_2026_client():
    async with _mcp_http_client() as client:
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": _MODERN_VERSION,
            "MCP-Method": "tools/call",
            "MCP-Name": "reports__pin",
        }
        with patch(
            "reporting.services.mcp_builtins.reports.report_store.pin_report",
            new_callable=AsyncMock,
        ) as pin:
            resp = await client.post(
                "/api/v1/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "reports__pin",
                        "arguments": {"report_id": "r1", "pinned": []},
                        "_meta": _MODERN_META,
                    },
                },
            )

    body = resp.json()
    assert "error" not in body, "a refused call must be a result, not a JSON-RPC protocol error"
    # ...but still flagged as a failed call, the way the 1.x SDK reported it.
    assert body["result"]["isError"] is True
    assert "Input validation error" in json.loads(body["result"]["content"][0]["text"])["error"]
    pin.assert_not_awaited()


async def test_a_successful_call_is_not_flagged_as_an_error():
    """is_error must stay false for a call that actually ran."""
    async with _mcp_http_client() as client:
        with patch(
            "reporting.services.mcp_builtins.graph.reporting_neo4j.fetch_graph_schema",
            new_callable=AsyncMock,
            return_value={"labels": ["CVE"], "relationship_types": [], "property_keys": [], "indexes": []},
        ):
            resp = await client.post(
                "/api/v1/mcp",
                headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "graph__schema", "arguments": {}},
                },
            )

    assert resp.json()["result"]["isError"] is False
