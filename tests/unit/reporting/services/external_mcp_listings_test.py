import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

import pytest
from mcp.types import Tool, ToolAnnotations
from sqlalchemy.pool import NullPool

from reporting.authnz import CurrentUser
from reporting.schema.external_mcp import ExternalMCPProxy
from reporting.schema.report_config import User
from reporting.services import external_mcp, external_mcp_listings, report_store
from reporting.services.external_mcp_listings import Listing, ListingKey
from reporting.services.report_store.sql import SQLModelReportStore

KEY = ListingKey("u1", "drive", "fp")


@pytest.fixture(autouse=True)
async def store(sqlite_schema_engine, mocker):
    # A file and a connection per session: a shared in-memory connection would
    # let concurrent claims see each other's uncommitted writes.
    engine = sqlite_schema_engine("listings.db", poolclass=NullPool)
    mocker.patch.object(external_mcp.settings, "MCP_EXTERNAL_DISCOVERY_TTL_SECONDS", 60)
    mocker.patch.object(external_mcp.settings, "MCP_EXTERNAL_DISCOVERY_MAX_AGE_SECONDS", 3600)
    mocker.patch.object(external_mcp_listings, "_POLL_SECONDS", 0.01)
    external_mcp_listings._refreshes.clear()
    instance = SQLModelReportStore()
    with (
        patch("reporting.services.report_store.sql._get_engine", return_value=engine),
        patch.object(report_store, "get_store", return_value=instance),
    ):
        yield instance
        await settle()
    external_mcp_listings._refreshes.clear()
    await engine.dispose()


async def settle():
    """Let every background refresh finish."""
    while tasks := [
        *external_mcp_listings._refreshes.values(),
        *external_mcp_listings._detached,
        *external_mcp._warming,
    ]:
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)


def listing(name="read"):
    return Listing([Tool(name=name, input_schema={"type": "object"})])


async def claim(claimant, key=KEY, at=None):
    now = int(time.time()) if at is None else at
    return await report_store.claim_external_mcp_tool_listing(
        *key, claimant=claimant, expires_at=now + 30, now=now, fetched_before=now - 60, failed_before=now - 30
    )


async def put(name="old", age=0, key=KEY):
    now = int(time.time())
    assert await claim("seed", key=key)
    assert await report_store.store_external_mcp_tool_listing(
        *key, claimant="seed", listing_json=listing(name).dump(), fetched_at=now - age, prune_before=0
    )


def names(result):
    return [tool.name for tool in result[0].tools], result[1]


async def test_a_missing_listing_is_fetched_once_then_served(store):
    discover = AsyncMock(return_value=listing())
    assert names(await external_mcp_listings.get(KEY, discover)) == (["read"], "live")
    assert names(await external_mcp_listings.get(KEY, discover)) == (["read"], "stored")
    assert discover.await_count == 1


async def test_an_old_listing_is_served_while_it_is_refreshed(store):
    await put(age=61)
    gate = asyncio.Event()

    async def discover():
        await gate.wait()
        return listing("new")

    # Answers although the refresh cannot finish yet.
    assert names(await external_mcp_listings.get(KEY, discover)) == (["old"], "stored")
    gate.set()
    await settle()
    assert names(await external_mcp_listings.get(KEY, discover)) == (["new"], "stored")


async def test_a_listing_past_the_maximum_age_is_not_used(store):
    await put(age=3601)
    assert names(await external_mcp_listings.get(KEY, AsyncMock(return_value=listing("new")))) == (["new"], "live")


async def test_concurrent_callers_in_one_process_share_a_refresh(store):
    async def slow():
        await asyncio.sleep(0.05)
        return listing()

    discover = AsyncMock(side_effect=slow)
    results = await asyncio.gather(*(external_mcp_listings.get(KEY, discover) for _ in range(5)))
    assert all(names(result)[0] == ["read"] for result in results)
    assert discover.await_count == 1


async def test_a_caller_waits_for_another_process_refresh(store):
    now = int(time.time())
    assert await claim("other")
    discover = AsyncMock(return_value=listing("mine"))
    waiting = asyncio.create_task(external_mcp_listings.get(KEY, discover))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    await report_store.store_external_mcp_tool_listing(
        *KEY, claimant="other", listing_json=listing("theirs").dump(), fetched_at=now, prune_before=0
    )
    assert names(await waiting) == (["theirs"], "stored")
    discover.assert_not_awaited()


async def test_a_dead_process_claim_is_taken_over(store):
    now = int(time.time())
    assert await claim("dead", at=now - 31)
    assert names(await external_mcp_listings.get(KEY, AsyncMock(return_value=listing()))) == (["read"], "live")


async def test_waiting_on_another_process_is_bounded(store, mocker):
    mocker.patch.object(external_mcp_listings, "_WAIT_SECONDS", 0.05)
    await claim("other")
    assert names(await external_mcp_listings.get(KEY, AsyncMock(return_value=listing()))) == (["read"], "live")


async def test_a_cancelled_caller_does_not_cancel_the_shared_refresh(store):
    gate = asyncio.Event()
    started = asyncio.Event()

    async def discover():
        started.set()
        await gate.wait()
        return listing()

    caller = asyncio.create_task(external_mcp_listings.get(KEY, discover))
    await started.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    gate.set()
    await settle()
    row = await report_store.get_external_mcp_tool_listing(*KEY)
    assert row["listing_json"] and row["refresh_claimant"] is None


async def test_a_refresh_that_outlives_its_row_stores_nothing(store):
    """A disconnect must not be undone by a listing fetched before it."""
    gate = asyncio.Event()
    started = asyncio.Event()

    async def discover():
        started.set()
        await gate.wait()
        return listing("before-disconnect")

    waiting = asyncio.create_task(external_mcp_listings.get(KEY, discover))
    await started.wait()
    await external_mcp_listings.invalidate("u1", "drive")
    # A caller after the disconnect does not join the refresh from before it.
    assert names(await external_mcp_listings.get(KEY, AsyncMock(return_value=listing("after")))) == (["after"], "live")
    gate.set()
    await waiting
    await settle()
    assert "after" in (await report_store.get_external_mcp_tool_listing(*KEY))["listing_json"]


async def test_a_caller_joining_a_refresh_whose_claim_was_lost_gets_the_new_listing(store):
    """Another process handles the disconnect, so this one still offers its old refresh to join."""
    gate = asyncio.Event()
    started = asyncio.Event()
    calls = []

    async def discover():
        calls.append(None)
        if len(calls) == 1:
            started.set()
            await gate.wait()
            return listing("before-disconnect")
        return listing("after-disconnect")

    before = asyncio.create_task(external_mcp_listings.get(KEY, discover))
    await started.wait()
    await report_store.delete_external_mcp_tool_listings("u1", "drive")
    after = asyncio.create_task(external_mcp_listings.get(KEY, discover))
    await asyncio.sleep(0.05)
    assert len(calls) == 1  # It did join.
    gate.set()
    assert [names(await task)[0] for task in (before, after)] == [["after-disconnect"]] * 2


async def test_an_oversized_listing_from_a_lost_claim_is_not_returned(store, mocker):
    mocker.patch.object(external_mcp_listings, "_MAX_LISTING_BYTES", 10)

    async def discover():
        await report_store.delete_external_mcp_tool_listings("u1", "drive")
        return listing()

    assert await external_mcp_listings._refresh(KEY, discover) is None


@pytest.mark.parametrize("outcome", ["fetched", "failed"])
async def test_a_delayed_refresh_does_not_repeat_what_another_process_just_did(store, outcome):
    """It decided to refresh from a row that was read before the other process finished."""
    if outcome == "fetched":
        await put("theirs")
    else:
        now = int(time.time())
        assert await claim("other")
        assert await report_store.release_external_mcp_tool_listing(*KEY, claimant="other", failed_at=now, now=now)
    discover = AsyncMock(return_value=listing("mine"))
    assert await external_mcp_listings._refresh(KEY, discover) is None
    discover.assert_not_awaited()


async def test_invalidation_is_scoped_to_the_user_and_proxy(store):
    others = [ListingKey("u1", "mail", "fp"), ListingKey("u2", "drive", "fp")]
    for key in (KEY, *others):
        await put(key=key)
    await external_mcp_listings.invalidate("u1", "drive")
    assert await report_store.get_external_mcp_tool_listing(*KEY) is None
    for key in others:
        assert await report_store.get_external_mcp_tool_listing(*key) is not None


async def test_a_failed_refresh_keeps_the_old_listing_and_backs_off(store):
    await put(age=61)
    discover = AsyncMock(side_effect=RuntimeError("down"))
    for _ in range(3):
        assert names(await external_mcp_listings.get(KEY, discover)) == (["old"], "stored")
        await settle()
    assert discover.await_count == 1


async def test_a_failure_with_nothing_stored_is_remembered_briefly(store, mocker):
    discover = AsyncMock(side_effect=RuntimeError("down"))
    with pytest.raises(RuntimeError, match="down"):
        await external_mcp_listings.get(KEY, discover)
    await settle()
    with pytest.raises(external_mcp_listings.ListingUnavailable):
        await external_mcp_listings.get(KEY, discover)
    assert discover.await_count == 1
    mocker.patch.object(external_mcp_listings, "_FAILURE_BACKOFF_SECONDS", 0)
    assert names(await external_mcp_listings.get(KEY, AsyncMock(return_value=listing()))) == (["read"], "live")


@pytest.mark.parametrize(
    "broken",
    ["get_external_mcp_tool_listing", "claim_external_mcp_tool_listing", "store_external_mcp_tool_listing"],
)
async def test_a_broken_store_never_costs_the_caller_the_listing(store, mocker, broken):
    mocker.patch.object(store, broken, side_effect=RuntimeError("database down"))
    assert names(await external_mcp_listings.get(KEY, AsyncMock(return_value=listing()))) == (["read"], "live")


async def test_a_refresh_is_bounded(store, mocker):
    mocker.patch.object(external_mcp_listings, "_REFRESH_TIMEOUT_SECONDS", 0.02)

    async def hang():
        await asyncio.sleep(10)

    with pytest.raises(TimeoutError):
        await external_mcp_listings.get(KEY, hang)
    assert (await report_store.get_external_mcp_tool_listing(*KEY))["refresh_claimant"] is None


async def test_an_oversized_listing_is_returned_but_not_stored(store, mocker):
    mocker.patch.object(external_mcp_listings, "_MAX_LISTING_BYTES", 10)
    assert names(await external_mcp_listings.get(KEY, AsyncMock(return_value=listing()))) == (["read"], "live")
    assert (await report_store.get_external_mcp_tool_listing(*KEY))["listing_json"] is None


async def test_storing_a_listing_prunes_rows_nobody_uses(store):
    abandoned = ListingKey("gone", "drive", "fp")
    await put(key=abandoned, age=7200)
    await external_mcp_listings.get(KEY, AsyncMock(return_value=listing()))
    assert await report_store.get_external_mcp_tool_listing(*abandoned) is None


async def test_pruning_spares_a_row_whose_claim_is_live(store):
    """The maximum age can be shorter than a claim, so an unexpired claim may look abandoned."""
    now = int(time.time())
    slow, dead = ListingKey("slow", "drive", "fp"), ListingKey("dead", "drive", "fp")
    assert await claim("slow", key=slow, at=now - 10)
    assert await claim("dead", key=dead, at=now - 31)
    assert await claim("quick")
    assert await report_store.store_external_mcp_tool_listing(
        *KEY, claimant="quick", listing_json=listing().dump(), fetched_at=now, prune_before=now - 5
    )
    assert await report_store.get_external_mcp_tool_listing(*dead) is None
    assert await report_store.store_external_mcp_tool_listing(
        *slow, claimant="slow", listing_json=listing().dump(), fetched_at=now, prune_before=now - 5
    )


# ── through external_mcp ────────────────────────────────────────────────────


def proxy(name="drive", **changes):
    return ExternalMCPProxy.model_validate(
        {
            "name": name,
            "url": "https://proxy.example/mcp",
            "auth_mode": "header_delegation",
            "header_mappings": {"email": "X-Email"},
            **changes,
        }
    )


def user(user_id="u1", email="a@example.test", permissions=("chat:tools:call",)):
    return CurrentUser(
        user=User(user_id=user_id, sub=user_id, iss="issuer", email=email, created_at="now", last_login="now"),
        jwt_claims={},
        permissions=frozenset(permissions),
    )


def tools(name="read", **annotations):
    return [
        Tool(
            name=f"ext__drive__{name}",
            input_schema={"type": "object"},
            annotations=ToolAnnotations(**annotations) if annotations else None,
        )
    ]


async def test_stored_listings_keep_schemas_and_annotations(store, mocker):
    discovered = tools(read_only_hint=True)
    live = mocker.patch.object(external_mcp, "list_proxy_tools", return_value=discovered)
    await external_mcp.discover_proxy_tools(proxy(), user())
    assert await external_mcp.discover_proxy_tools(proxy(), user()) == discovered
    assert live.await_count == 1


async def test_a_listing_is_never_shared_across_users_identities_or_configurations(store, mocker):
    live = mocker.patch.object(external_mcp, "list_proxy_tools", return_value=tools())
    await external_mcp.discover_proxy_tools(proxy(), user())
    await external_mcp.discover_proxy_tools(proxy(), user("u2"))
    await external_mcp.discover_proxy_tools(proxy(), user(email="changed@example.test"))
    await external_mcp.discover_proxy_tools(proxy(url="https://elsewhere.example/mcp"), user())
    assert live.await_count == 4


async def test_a_refusal_deletes_the_listing_but_an_outage_keeps_it(store, mocker):
    config, owner = proxy(user_authorization={"reauthorize_url": "https://proxy.example/accounts"}), user()
    key = external_mcp._listing_key(config, owner)
    await put(age=61, key=key)
    live = mocker.patch.object(
        external_mcp, "list_proxy_tools", side_effect=external_mcp.ExternalMCPGatewayBlocked(config, "unavailable")
    )
    await external_mcp.discover_proxy_tools(config, owner)
    await settle()
    assert (await report_store.get_external_mcp_tool_listing(*key))["listing_json"]

    live.side_effect = external_mcp.ExternalMCPGatewayBlocked(config, "authorization_required")
    mocker.patch.object(external_mcp_listings, "_FAILURE_BACKOFF_SECONDS", 0)
    await external_mcp.discover_proxy_tools(config, owner)
    await settle()
    assert await report_store.get_external_mcp_tool_listing(*key) is None


async def test_warming_fetches_ahead_and_a_turn_waits_on_it(store, mocker):
    gate = asyncio.Event()

    async def slow(_proxy, _user):
        await gate.wait()
        return tools()

    live = mocker.patch.object(external_mcp, "list_proxy_tools", side_effect=slow)
    mocker.patch.object(external_mcp.settings, "MCP_EXTERNAL_PROXIES", [proxy()])
    external_mcp.start_warming(user())
    await asyncio.sleep(0.05)
    turn = asyncio.create_task(external_mcp.list_tools_for_user(user()))
    await asyncio.sleep(0.05)
    assert not turn.done()
    gate.set()
    assert await turn == tools()
    await settle()
    external_mcp.start_warming(user())
    await settle()
    assert live.await_count == 1


async def test_warming_does_nothing_for_a_user_who_cannot_call_tools(store, mocker):
    live = mocker.patch.object(external_mcp, "list_proxy_tools", return_value=[])
    mocker.patch.object(external_mcp.settings, "MCP_EXTERNAL_PROXIES", [proxy()])
    external_mcp.start_warming(user(permissions=()))
    external_mcp.start_warming(None)
    await settle()
    live.assert_not_awaited()


async def test_a_stored_listing_restores_the_endpoints_the_server_advertised(store, mocker):
    config, owner = proxy(), user()
    mocker.patch.dict(external_mcp._advertised_upstream_urls, clear=True)

    async def live(_proxy, _user):
        external_mcp._advertised_upstream_urls["drive"] = frozenset({"https://upstream.example/mcp"})
        return tools()

    mocker.patch.object(external_mcp, "list_proxy_tools", side_effect=live)
    await external_mcp.discover_proxy_tools(config, owner)
    row = await report_store.get_external_mcp_tool_listing(*external_mcp._listing_key(config, owner))
    assert json.loads(row["listing_json"])["upstream_urls"] == ["https://upstream.example/mcp"]
    # Another process, which never contacted the server.
    external_mcp._advertised_upstream_urls.clear()
    await external_mcp.discover_proxy_tools(config, owner)
    assert external_mcp._advertised_upstream_urls["drive"] == frozenset({"https://upstream.example/mcp"})


async def test_a_stored_listing_without_aliases_withdraws_the_ones_this_process_knew(store, mocker):
    config, owner = proxy(), user()
    mocker.patch.dict(external_mcp._advertised_upstream_urls, {"drive": frozenset({"https://old.example/mcp"})})
    mocker.patch.object(external_mcp.settings, "MCP_EXTERNAL_PROXIES", [config])
    assert external_mcp.proxy_for_upstream_url("https://old.example/mcp") == config
    await put(key=external_mcp._listing_key(config, owner))
    await external_mcp.discover_proxy_tools(config, owner)
    assert external_mcp.proxy_for_upstream_url("https://old.example/mcp") is None
