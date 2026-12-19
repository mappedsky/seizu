import asyncio
from unittest.mock import AsyncMock, MagicMock

from cartography_sync import worker

_UNREACHABLE = RuntimeError("Failed client connect: dns error")


async def test_connect_retries_until_temporal_answers(monkeypatch):
    monkeypatch.setattr(worker, "CONNECT_INITIAL_DELAY_SECONDS", 0.001)
    client = MagicMock()
    connect = AsyncMock(side_effect=[_UNREACHABLE, _UNREACHABLE, client])
    monkeypatch.setattr(worker.Client, "connect", connect)

    result = await worker._connect("temporal:7233", "default", asyncio.Event())

    assert result is client
    assert connect.await_count == 3


async def test_connect_gives_up_when_shutdown_is_requested(monkeypatch):
    monkeypatch.setattr(worker, "CONNECT_INITIAL_DELAY_SECONDS", 60.0)
    connect = AsyncMock(side_effect=_UNREACHABLE)
    monkeypatch.setattr(worker.Client, "connect", connect)
    shutdown = asyncio.Event()
    shutdown.set()

    assert await worker._connect("temporal:7233", "default", shutdown) is None
    connect.assert_awaited_once()


async def test_run_worker_exits_without_polling_when_shutdown_precedes_temporal(monkeypatch):
    monkeypatch.setenv("CARTOGRAPHY_NEO4J_URI", "bolt://neo4j:7687")
    monkeypatch.setattr(worker, "_install_shutdown_handlers", lambda event: None)
    monkeypatch.setattr(worker, "_connect", AsyncMock(return_value=None))
    worker_cls = MagicMock()
    monkeypatch.setattr(worker, "Worker", worker_cls)

    await worker._run_worker()

    worker_cls.assert_not_called()
