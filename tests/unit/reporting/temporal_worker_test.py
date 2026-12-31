from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock


async def test_run_worker_starts_and_exits_on_shutdown(mocker):
    """_run_worker connects, starts the worker, waits for shutdown, then exits."""

    @asynccontextmanager
    async def _noop_resources():
        yield

    mocker.patch("reporting.temporal_worker._bootstrap")
    mocker.patch("reporting.temporal_worker.chat_worker_resources", _noop_resources)
    mocker.patch("reporting.worker_bootstrap.Client.connect", AsyncMock(return_value=MagicMock()))
    mocker.patch("reporting.temporal_worker.session_reaper_schedule.reconcile", AsyncMock())
    mocker.patch("reporting.temporal_worker.remediation_reconcile_schedule.reconcile", AsyncMock())
    mocker.patch("reporting.temporal_worker.graph_sync_schedule.reconcile", AsyncMock())

    mock_worker = AsyncMock()
    mocker.patch("reporting.temporal_worker.Worker", return_value=mock_worker)

    import reporting.temporal_worker as tw

    tw._shutdown_event.set()
    try:
        from reporting.temporal_worker import _run_worker

        await _run_worker()
    finally:
        tw._shutdown_event.clear()

    mock_worker.__aenter__.assert_called_once()


async def test_main_is_noop_when_worker_disabled(mocker):
    mocker.patch("reporting.temporal_worker.settings.TEMPORAL_WORKER_ENABLED", False)
    run = mocker.patch("reporting.temporal_worker._run_worker", AsyncMock())

    from reporting.temporal_worker import main

    main()

    run.assert_not_called()


async def test_main_runs_worker_when_enabled(mocker):
    mocker.patch("reporting.temporal_worker.settings.TEMPORAL_WORKER_ENABLED", True)
    mock_run = mocker.patch("asyncio.run")

    from reporting.temporal_worker import main

    main()

    assert mock_run.called
    # The coroutine passed to asyncio.run should be _run_worker
    coro = mock_run.call_args[0][0]
    assert hasattr(coro, "cr_code")
    assert "_run_worker" in coro.cr_code.co_qualname
    coro.close()  # prevent ResourceWarning


async def test_the_worker_reconciles_the_session_reap_schedule(mocker):
    """The sweep is a Temporal Schedule, not a task in this process: replicas are
    ordinary, and a timer in each of them would race over the same deletions.
    Reconciling from every replica is the idempotent half of that trade."""

    @asynccontextmanager
    async def _noop_resources():
        yield

    mocker.patch("reporting.temporal_worker._bootstrap")
    mocker.patch("reporting.temporal_worker.chat_worker_resources", _noop_resources)
    mocker.patch("reporting.worker_bootstrap.Client.connect", AsyncMock(return_value=MagicMock()))
    mocker.patch("reporting.temporal_worker.Worker", return_value=AsyncMock())
    reconcile = mocker.patch("reporting.temporal_worker.session_reaper_schedule.reconcile", AsyncMock())
    remediation = mocker.patch("reporting.temporal_worker.remediation_reconcile_schedule.reconcile", AsyncMock())
    graph_sync = mocker.patch("reporting.temporal_worker.graph_sync_schedule.reconcile", AsyncMock())

    import reporting.temporal_worker as tw

    tw._shutdown_event.set()
    try:
        await tw._run_worker()
    finally:
        tw._shutdown_event.clear()

    reconcile.assert_awaited_once()
    remediation.assert_awaited_once()
    graph_sync.assert_awaited_once()


async def test_bootstrap_installs_handlers(mocker):
    installed = mocker.patch(
        "reporting.temporal_worker.install_shutdown_handlers",
    )
    from reporting.temporal_worker import _bootstrap

    _bootstrap()

    installed.assert_called_once()


async def test_run_worker_exits_without_polling_when_temporal_never_answers(mocker):
    """Shutdown during the Temporal connect retry ends the run before any worker starts."""

    @asynccontextmanager
    async def _noop_resources():
        yield

    mocker.patch("reporting.temporal_worker._bootstrap")
    mocker.patch("reporting.temporal_worker.chat_worker_resources", _noop_resources)
    mocker.patch("reporting.temporal_worker.connect_temporal", AsyncMock(return_value=None))
    worker_cls = mocker.patch("reporting.temporal_worker.Worker")
    reconcile = mocker.patch("reporting.temporal_worker.session_reaper_schedule.reconcile", AsyncMock())

    from reporting.temporal_worker import _run_worker

    await _run_worker()

    worker_cls.assert_not_called()
    reconcile.assert_not_awaited()


async def test_the_worker_warms_model_metadata_before_connecting(mocker):
    @asynccontextmanager
    async def _noop_resources():
        yield

    calls = mocker.Mock()
    mocker.patch("reporting.settings.CHAT_ENABLED", True)
    mocker.patch("reporting.temporal_worker._bootstrap")
    mocker.patch("reporting.temporal_worker.chat_worker_resources", _noop_resources)
    warm = mocker.patch("reporting.temporal_worker.chat_models.warm_model_metadata")
    connect = mocker.patch("reporting.temporal_worker.connect_temporal", AsyncMock(return_value=None))
    calls.attach_mock(warm, "warm")
    calls.attach_mock(connect, "connect")

    from reporting.temporal_worker import _run_worker

    await _run_worker()

    assert [call[0] for call in calls.mock_calls] == ["warm", "connect"]
