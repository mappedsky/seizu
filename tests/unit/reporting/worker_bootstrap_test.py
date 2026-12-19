import asyncio
import logging
import signal
from unittest.mock import AsyncMock, MagicMock

import pytest

from reporting.worker_bootstrap import (
    chat_worker_resources,
    connect_temporal,
    initialize_report_store,
    install_shutdown_handlers,
)

_UNREACHABLE = RuntimeError("Failed client connect: dns error")


def test_install_shutdown_handlers_sets_event_on_sigterm():
    event = asyncio.Event()
    logger = logging.getLogger(__name__)
    install_shutdown_handlers(event, logger)

    signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

    assert event.is_set()


def test_install_shutdown_handlers_sets_event_on_sigint():
    event = asyncio.Event()
    logger = logging.getLogger(__name__)
    install_shutdown_handlers(event, logger)

    signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

    assert event.is_set()


async def test_initialize_report_store_validates_and_initializes(mocker):
    validate = mocker.patch("reporting.worker_bootstrap.settings.validate_persistence_settings")
    init = mocker.patch("reporting.worker_bootstrap.report_store.initialize", AsyncMock())

    await initialize_report_store()

    validate.assert_called_once_with()
    init.assert_awaited_once()


async def test_chat_worker_resources_initializes_and_closes(mocker):
    mocker.patch("reporting.worker_bootstrap.initialize_report_store", AsyncMock())
    validate_chat = mocker.patch(
        "reporting.services.chat_graph.validate_chat_llm_config",
        AsyncMock(),
    )
    init_chat = mocker.patch(
        "reporting.services.chat_graph.initialize_chat_checkpoints",
        AsyncMock(),
    )
    close_chat = mocker.patch(
        "reporting.services.chat_graph.close_chat_checkpoints",
        AsyncMock(),
    )

    async with chat_worker_resources():
        pass

    validate_chat.assert_awaited_once()
    init_chat.assert_awaited_once()
    close_chat.assert_awaited_once()


async def test_chat_worker_resources_closes_on_exception(mocker):
    mocker.patch("reporting.worker_bootstrap.initialize_report_store", AsyncMock())
    mocker.patch("reporting.services.chat_graph.validate_chat_llm_config", AsyncMock())
    mocker.patch("reporting.services.chat_graph.initialize_chat_checkpoints", AsyncMock())
    close_chat = mocker.patch(
        "reporting.services.chat_graph.close_chat_checkpoints",
        AsyncMock(),
    )

    with pytest.raises(RuntimeError):
        async with chat_worker_resources():
            raise RuntimeError("boom")

    close_chat.assert_awaited_once()


async def test_connect_temporal_retries_until_the_server_answers(mocker):
    mocker.patch("reporting.worker_bootstrap.TEMPORAL_CONNECT_INITIAL_DELAY_SECONDS", 0.001)
    client = MagicMock()
    connect = mocker.patch(
        "reporting.worker_bootstrap.Client.connect",
        AsyncMock(side_effect=[_UNREACHABLE, _UNREACHABLE, client]),
    )
    interceptors = [object()]

    result = await connect_temporal(
        asyncio.Event(),
        logging.getLogger(__name__),
        address="temporal:7233",
        namespace="default",
        interceptors=interceptors,
    )

    assert result is client
    assert connect.await_count == 3
    connect.assert_awaited_with("temporal:7233", namespace="default", interceptors=interceptors)


async def test_connect_temporal_backs_off_to_a_cap(mocker):
    mocker.patch("reporting.worker_bootstrap.TEMPORAL_CONNECT_INITIAL_DELAY_SECONDS", 1.0)
    mocker.patch("reporting.worker_bootstrap.TEMPORAL_CONNECT_MAX_DELAY_SECONDS", 4.0)
    mocker.patch(
        "reporting.worker_bootstrap.Client.connect",
        AsyncMock(side_effect=[_UNREACHABLE] * 4 + [MagicMock()]),
    )
    waits = []

    async def _no_wait(awaitable, timeout):
        awaitable.close()
        waits.append(timeout)
        raise TimeoutError

    mocker.patch("reporting.worker_bootstrap.asyncio.wait_for", _no_wait)

    await connect_temporal(asyncio.Event(), logging.getLogger(__name__), address="t:7233", namespace="default")

    assert waits == [1.0, 2.0, 4.0, 4.0]


async def test_connect_temporal_gives_up_when_shutdown_is_requested(mocker):
    mocker.patch("reporting.worker_bootstrap.TEMPORAL_CONNECT_INITIAL_DELAY_SECONDS", 60.0)
    connect = mocker.patch("reporting.worker_bootstrap.Client.connect", AsyncMock(side_effect=_UNREACHABLE))
    shutdown = asyncio.Event()
    shutdown.set()

    result = await connect_temporal(shutdown, logging.getLogger(__name__), address="t:7233", namespace="default")

    assert result is None
    connect.assert_awaited_once()


async def test_connect_temporal_does_not_swallow_other_errors(mocker):
    mocker.patch("reporting.worker_bootstrap.Client.connect", AsyncMock(side_effect=ValueError("bad config")))

    with pytest.raises(ValueError):
        await connect_temporal(asyncio.Event(), logging.getLogger(__name__), address="t:7233", namespace="default")
