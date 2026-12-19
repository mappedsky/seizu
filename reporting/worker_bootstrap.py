"""Shared lifecycle helpers for long-running Seizu worker processes."""

import asyncio
import logging
import signal
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from types import FrameType
from typing import Any

from temporalio.client import Client
from temporalio.service import RPCError

from reporting import settings
from reporting.services import report_store


def install_shutdown_handlers(event: asyncio.Event, logger: logging.Logger) -> None:
    """Set ``event`` when the process receives a normal shutdown signal."""

    def finalizer(sig: int, frame: FrameType | None) -> None:
        logger.info("Shutdown signal caught", extra={"signal": sig})
        event.set()

    signal.signal(signal.SIGTERM, finalizer)
    signal.signal(signal.SIGINT, finalizer)


TEMPORAL_CONNECT_INITIAL_DELAY_SECONDS = 1.0
TEMPORAL_CONNECT_MAX_DELAY_SECONDS = 10.0


async def connect_temporal(
    shutdown: asyncio.Event,
    logger: logging.Logger,
    *,
    address: str,
    namespace: str,
    interceptors: Sequence[Any] = (),
) -> Client | None:
    """Connect to Temporal, retrying with capped backoff until it answers.

    A worker may start before the Temporal frontend is reachable, whatever
    started it, so an unreachable server is waited for rather than fatal
    (WF-023). Returns ``None`` if ``shutdown`` is set before a connection is
    made; the caller then exits without starting a worker.
    """
    delay = TEMPORAL_CONNECT_INITIAL_DELAY_SECONDS
    while True:
        try:
            return await Client.connect(address, namespace=namespace, interceptors=interceptors)
        except (RuntimeError, RPCError) as exc:
            logger.warning(
                "Temporal is not reachable yet; retrying",
                extra={"address": address, "retry_in_seconds": delay, "error": str(exc)},
            )
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=delay)
            return None
        except TimeoutError:
            delay = min(delay * 2, TEMPORAL_CONNECT_MAX_DELAY_SECONDS)


async def initialize_report_store() -> None:
    """Validate persistence configuration and upgrade the report-store schema."""
    settings.validate_persistence_settings()
    settings.validate_sandbox_settings()
    await report_store.initialize()


@asynccontextmanager
async def chat_worker_resources() -> AsyncIterator[None]:
    """Own report-store and chat-checkpointer lifecycle for headless workers."""
    from reporting.services.chat_graph import (
        close_chat_checkpoints,
        initialize_chat_checkpoints,
        validate_chat_llm_config,
    )

    await initialize_report_store()
    await validate_chat_llm_config()
    await initialize_chat_checkpoints()
    try:
        yield
    finally:
        await close_chat_checkpoints()
