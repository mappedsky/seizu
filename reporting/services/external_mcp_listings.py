"""Each user's external MCP tool listings, kept in the report store and refreshed behind use.

A listing younger than ``MCP_EXTERNAL_DISCOVERY_TTL_SECONDS`` is used as it is.
An older one is still used, while a refresh runs in the background, until
``MCP_EXTERNAL_DISCOVERY_MAX_AGE_SECONDS``. Past that, or with none stored, the
caller waits for one. One process refreshes a listing at a time, holding a
claim on its row; a refresh whose row was deleted meanwhile stores nothing.

This module never decides who may see a listing: the key names the user and
fingerprints the identity it was fetched with. Decisions: AGT-065.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import Context
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple, Self

from mcp.types import Tool

from reporting import settings
from reporting.services import report_store, telemetry

logger = logging.getLogger(__name__)

# A claim outlives the refresh it covers, so only a process that died leaves one.
_CLAIM_SECONDS = 30
_REFRESH_TIMEOUT_SECONDS = 25
# How long a caller with nothing to use waits on another process's refresh
# before it lists for itself.
_WAIT_SECONDS = 30.0
_POLL_SECONDS = 0.1
# How long a proxy that failed is left alone.
_FAILURE_BACKOFF_SECONDS = 30
# A larger listing is returned but not stored.
_MAX_LISTING_BYTES = 4 * 1024 * 1024


class ListingUnavailable(RuntimeError):
    """The proxy failed moments ago and there is no stored listing to use."""


class ListingKey(NamedTuple):
    user_id: str
    proxy_name: str
    # Of the proxy's configuration and the identity sent to it.
    fingerprint: str


@dataclass(frozen=True)
class Listing:
    tools: list[Tool]
    # Endpoint aliases the server advertised with it, which skill dependencies
    # may be matched on in a process that never contacted the server.
    upstream_urls: tuple[str, ...] = ()

    def dump(self) -> str:
        return json.dumps(
            {
                "tools": [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in self.tools],
                "upstream_urls": list(self.upstream_urls),
            }
        )

    @classmethod
    def load(cls, raw: str) -> Self:
        data = json.loads(raw)
        return cls([Tool.model_validate(tool) for tool in data["tools"]], tuple(data["upstream_urls"]))


Discover = Callable[[], Awaitable[Listing]]

# This process's running refreshes; also what keeps the tasks referenced.
_refreshes: dict[ListingKey, asyncio.Task[Listing | None]] = {}
# Running refreshes that were invalidated, so no new caller may join them.
_detached: set[asyncio.Task[Listing | None]] = set()


def enabled() -> bool:
    return settings.MCP_EXTERNAL_DISCOVERY_TTL_SECONDS > 0


def _max_age() -> int:
    return max(settings.MCP_EXTERNAL_DISCOVERY_MAX_AGE_SECONDS, settings.MCP_EXTERNAL_DISCOVERY_TTL_SECONDS)


def _usable(row: dict[str, Any] | None, now: float) -> bool:
    return bool(row and row["listing_json"] and row["fetched_at"] is not None and now - row["fetched_at"] < _max_age())


def _failing(row: dict[str, Any] | None, now: float) -> bool:
    return bool(row and row["failed_at"] is not None and now - row["failed_at"] < _FAILURE_BACKOFF_SECONDS)


def _claimed(row: dict[str, Any] | None, now: float) -> bool:
    return bool(row and row["refresh_claimant"] and (row["refresh_claim_expires_at"] or 0) > now)


def _refresh_due(row: dict[str, Any] | None, now: float) -> bool:
    """Whether to refresh now: the listing is old, and nobody is on it or has just failed at it."""
    if row is None:
        return True
    if _failing(row, now) or _claimed(row, now):
        return False
    return not _usable(row, now) or now - row["fetched_at"] >= settings.MCP_EXTERNAL_DISCOVERY_TTL_SECONDS


async def get(key: ListingKey, discover: Discover) -> tuple[Listing, Literal["stored", "live"]]:
    """The listing for ``key`` and where it came from.

    Raises whatever ``discover`` raises when it had to be asked, and
    ``ListingUnavailable`` for a proxy that failed moments ago. A store that
    cannot be read never fails the caller: the listing is fetched instead.
    """
    deadline = time.monotonic() + _WAIT_SECONDS
    while True:
        try:
            row = await report_store.get_external_mcp_tool_listing(*key)
        except Exception:
            logger.warning("Could not read the stored tool listing of proxy %s", key.proxy_name, exc_info=True)
            return await discover(), "live"
        now = time.time()
        if row is not None and _usable(row, now):
            try:
                listing = Listing.load(row["listing_json"])
            except (ValueError, KeyError, TypeError):
                logger.warning("Ignoring an unreadable stored tool listing of proxy %s", key.proxy_name)
                return await discover(), "live"
            if _refresh_due(row, now):
                _start_refresh(key, discover)
            return listing, "stored"
        if _failing(row, now):
            raise ListingUnavailable(f"External MCP proxy '{key.proxy_name}' failed moments ago")
        if key in _refreshes or not _claimed(row, now):
            # Shielded: the refresh is shared, so a caller that is cancelled
            # does not take it away from the others waiting on it.
            refreshed = await asyncio.shield(_start_refresh(key, discover))
            if refreshed is not None:
                return refreshed, "live"
        if time.monotonic() >= deadline:
            return await discover(), "live"
        await asyncio.sleep(_POLL_SECONDS)


async def warm(key: ListingKey, discover: Discover) -> None:
    """Start a refresh if the listing is missing or due for one, without waiting for it."""
    if _refresh_due(await report_store.get_external_mcp_tool_listing(*key), time.time()):
        _start_refresh(key, discover)


async def invalidate(user_id: str, proxy_name: str | None = None) -> None:
    """Delete a user's stored listings, for one proxy or all, in every process."""
    if not enabled():
        return
    # Detached, not cancelled: whoever is waiting on one still gets an answer,
    # but the next caller starts afresh, and with its row gone it stores nothing.
    for key in [key for key in _refreshes if key.user_id == user_id and proxy_name in (None, key.proxy_name)]:
        _detached.add(task := _refreshes.pop(key))
        task.add_done_callback(_detached.discard)
    try:
        await report_store.delete_external_mcp_tool_listings(user_id, proxy_name)
    except Exception:
        logger.error("Could not delete stored external MCP tool listings", exc_info=True)


def _start_refresh(key: ListingKey, discover: Discover) -> asyncio.Task[Listing | None]:
    running = _refreshes.get(key)
    if running is not None and not running.done():
        return running
    # An empty context: the refresh may outlive the turn that started it, so it
    # must not carry that turn's budget, discovery scope or trace.
    task = asyncio.create_task(_refresh(key, discover), context=Context())
    _refreshes[key] = task

    def finished(done: asyncio.Task[Listing | None]) -> None:
        if _refreshes.get(key) is done:
            del _refreshes[key]
        # Retrieved here because nobody may be waiting on it.
        if not done.cancelled() and (error := done.exception()) is not None:
            logger.info("Listing the tools of proxy %s failed: %s", key.proxy_name, type(error).__name__)

    task.add_done_callback(finished)
    return task


async def _refresh(key: ListingKey, discover: Discover) -> Listing | None:
    """Discover and store one listing.

    None when there is nothing to hand on and the row must be read again:
    another process holds the claim or has just refreshed or failed, or this
    claim was lost while discovering. What was discovered under a lost claim
    may describe access that has since been withdrawn.
    """
    claimant = uuid.uuid4().hex
    now = int(time.time())
    try:
        claimed = await report_store.claim_external_mcp_tool_listing(
            *key,
            claimant=claimant,
            expires_at=now + _CLAIM_SECONDS,
            now=now,
            fetched_before=now - settings.MCP_EXTERNAL_DISCOVERY_TTL_SECONDS,
            failed_before=now - _FAILURE_BACKOFF_SECONDS,
        )
    except Exception:
        logger.warning("Could not claim the tool listing of proxy %s", key.proxy_name, exc_info=True)
        return await discover()
    if not claimed:
        return None
    try:
        with telemetry.span("mcp listing refresh", proxy=key.proxy_name):
            async with asyncio.timeout(_REFRESH_TIMEOUT_SECONDS):
                listing = await discover()
    except BaseException as exc:
        await _release(key, claimant, failed=isinstance(exc, Exception))
        raise
    listing_json = listing.dump()
    if len(listing_json.encode()) > _MAX_LISTING_BYTES:
        logger.warning("The tool listing of proxy %s is too large to store", key.proxy_name)
        return listing if await _release(key, claimant, failed=False) else None
    try:
        fetched_at = int(time.time())
        stored = await report_store.store_external_mcp_tool_listing(
            *key,
            claimant=claimant,
            listing_json=listing_json,
            fetched_at=fetched_at,
            prune_before=fetched_at - _max_age(),
        )
    except Exception:
        logger.warning("Could not store the tool listing of proxy %s", key.proxy_name, exc_info=True)
        return listing
    return listing if stored else None


async def _release(key: ListingKey, claimant: str, *, failed: bool) -> bool:
    """End a claim without storing a listing; False when it had already been lost."""
    now = int(time.time())
    try:
        return await report_store.release_external_mcp_tool_listing(
            *key, claimant=claimant, failed_at=now if failed else None, now=now
        )
    except Exception:
        logger.warning("Could not release the tool listing of proxy %s", key.proxy_name, exc_info=True)
        return True
