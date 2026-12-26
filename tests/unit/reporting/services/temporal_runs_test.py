import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import temporalio.api.common.v1 as common_pb
import temporalio.api.enums.v1 as enums_pb
import temporalio.api.failure.v1 as failure_pb
import temporalio.api.history.v1 as history_pb
import temporalio.client
import temporalio.service

from reporting.services import temporal_runs

_SQ_ID = "sq-abc123"
_WORKFLOW_ID = f"seizu:cve_repo_report:{_SQ_ID}:2024-01-01T00:00:00+00:00"


def _payloads(value):
    return common_pb.Payloads(
        payloads=[
            common_pb.Payload(
                metadata={"encoding": b"json/plain"},
                data=json.dumps(value).encode(),
            )
        ]
    )


def _event(event_id, **attrs):
    event = history_pb.HistoryEvent(event_id=event_id, **attrs)
    event.event_time.FromDatetime(datetime(2024, 1, 1, 0, event_id, 0))
    return event


async def _aiter(items):
    for item in items:
        yield item


def _mock_client(mocker, *, executions=None, handle=None):
    client = MagicMock()
    captured = {}

    def _list_workflows(query, limit=None):
        captured["query"] = query
        captured["limit"] = limit
        return _aiter(executions or [])

    client.list_workflows = _list_workflows
    if handle is not None:
        client.get_workflow_handle = MagicMock(return_value=handle)
    mocker.patch.object(temporal_runs, "_get_client", new=AsyncMock(return_value=client))
    return client, captured


def _mock_handle(
    events,
    *,
    status=temporalio.client.WorkflowExecutionStatus.COMPLETED,
    pending=(),
    result=None,
):
    handle = MagicMock()
    handle.describe = AsyncMock(
        return_value=SimpleNamespace(
            run_id="run-1",
            status=status,
            start_time=datetime(2024, 1, 1, tzinfo=UTC),
            close_time=datetime(2024, 1, 1, 1, tzinfo=UTC),
            raw_description=SimpleNamespace(pending_activities=list(pending)),
        )
    )
    handle.fetch_history_events = lambda **kwargs: _aiter(events)
    handle.result = AsyncMock(return_value=result)
    return handle


# ---------------------------------------------------------------------------
# workflow_id_matches
# ---------------------------------------------------------------------------


def test_workflow_id_matches():
    assert temporal_runs.workflow_id_matches(_SQ_ID, _WORKFLOW_ID)
    # Timestamp segment may itself contain colons.
    assert temporal_runs.workflow_id_matches("sq1", "seizu:cve_repo_report:sq1:2024-01-01T00:00:00+00:00")
    assert temporal_runs.workflow_id_matches(
        _SQ_ID,
        f"seizu-workflow:{_SQ_ID}-2026-07-16T12:00:00Z",
    )
    assert temporal_runs.workflow_id_matches(
        _SQ_ID,
        f"seizu-workflow:{_SQ_ID}:run:2026-07-16T12:00:00Z",
    )
    assert temporal_runs.workflow_id_matches(
        _SQ_ID,
        f"seizu-workflow:{_SQ_ID}:trigger:source-workflow:source-run",
    )


def test_workflow_id_matches_rejects_foreign_ids():
    assert not temporal_runs.workflow_id_matches("other-sq", _WORKFLOW_ID)
    assert not temporal_runs.workflow_id_matches(_SQ_ID, f"other:{_SQ_ID}:x:y")
    assert not temporal_runs.workflow_id_matches(_SQ_ID, f"seizu::{_SQ_ID}:x")
    # Workflow-name segment must be a registered workflow.
    assert not temporal_runs.workflow_id_matches(_SQ_ID, f"seizu:not_a_registered_workflow:{_SQ_ID}:x")
    assert not temporal_runs.workflow_id_matches(_SQ_ID, "seizu:cve_repo_report")
    assert not temporal_runs.workflow_id_matches(
        _SQ_ID,
        f"seizu-workflow:{_SQ_ID}-2026-07-16T12:00:00Z:activity:1:cartography_sync",
    )
    assert not temporal_runs.workflow_id_matches(
        _SQ_ID,
        f"seizu-workflow:{_SQ_ID}:run:2026-07-16T12:00:00Z:stage:1:activity:1:child",
    )
    assert not temporal_runs.workflow_id_matches(
        _SQ_ID,
        f"seizu-workflow:{_SQ_ID}:trigger:source:run:stage:1:activity:1:child",
    )
    assert not temporal_runs.workflow_id_matches(
        _SQ_ID,
        f"seizu-workflow-poll:{_SQ_ID}-2026-07-16T12:00:00Z",
    )
    assert not temporal_runs.workflow_id_matches(
        _SQ_ID,
        f"seizu-workflow:{_SQ_ID}-not-a-schedule-time",
    )


async def test_get_client_caches_and_wraps_connection_errors(mocker):
    temporal_runs._client = None
    client = object()
    connect = mocker.patch("temporalio.client.Client.connect", new=AsyncMock(return_value=client))
    assert await temporal_runs._get_client() is client
    assert await temporal_runs._get_client() is client
    connect.assert_awaited_once()
    temporal_runs._client = None
    connect.side_effect = RuntimeError("offline")
    try:
        await temporal_runs._get_client()
        raise AssertionError("expected unavailable")
    except temporal_runs.TemporalUnavailableError:
        pass
    finally:
        temporal_runs._client = None


def test_small_visibility_helpers():
    assert temporal_runs.workflow_id_matches(_SQ_ID, f"seizu-workflow:{_SQ_ID}:manual:request")
    assert temporal_runs._event_time(history_pb.HistoryEvent()) is None
    assert temporal_runs._failure_summary(None) is None
    assert temporal_runs._retry_state_label(0) is None


# ---------------------------------------------------------------------------
# list_workflow_runs
# ---------------------------------------------------------------------------


async def test_list_workflow_runs(mocker):
    executions = [
        SimpleNamespace(
            id=_WORKFLOW_ID,
            run_id="run-1",
            status=temporalio.client.WorkflowExecutionStatus.FAILED,
            start_time=datetime(2024, 1, 1, tzinfo=UTC),
            close_time=datetime(2024, 1, 1, 1, tzinfo=UTC),
            history_length=42,
        ),
        SimpleNamespace(
            id=_WORKFLOW_ID,
            run_id="run-2",
            status=None,
            start_time=None,
            close_time=None,
            history_length=None,
        ),
        SimpleNamespace(
            id=f"seizu-workflow:{_SQ_ID}-2026-07-16T12:00:00Z",
            run_id="run-3",
            status=temporalio.client.WorkflowExecutionStatus.COMPLETED,
            start_time=datetime(2026, 7, 16, 12, tzinfo=UTC),
            close_time=datetime(2026, 7, 16, 13, tzinfo=UTC),
            history_length=24,
        ),
    ]
    _, captured = _mock_client(mocker, executions=executions)

    runs = await temporal_runs.list_workflow_runs(_SQ_ID, limit=10)

    assert captured["limit"] == 10
    # One STARTS_WITH clause per registered workflow.
    assert f'WorkflowId STARTS_WITH "seizu:cve_repo_report:{_SQ_ID}:"' in captured["query"]
    assert f'WorkflowId STARTS_WITH "seizu:cve_dependency_remediation:{_SQ_ID}:"' in captured["query"]
    assert [r.status for r in runs] == ["failed", "unknown", "completed"]
    assert runs[0].workflow_name == "cve_repo_report"
    assert runs[0].start_time == "2024-01-01T00:00:00+00:00"
    assert runs[0].history_length == 42
    assert runs[1].start_time is None
    assert runs[2].workflow_name == "configured"


async def test_list_workflow_runs_reports_mutex_waiting(mocker):
    workflow_id = f"seizu-workflow:{_SQ_ID}:manual:request"
    mutex_id = f"seizu-configured-workflow-mutex:{_SQ_ID}"
    executions = [
        SimpleNamespace(
            id=workflow_id,
            run_id="run-waiting",
            status=temporalio.client.WorkflowExecutionStatus.RUNNING,
            start_time=datetime(2024, 1, 1, tzinfo=UTC),
            close_time=None,
            history_length=3,
        )
    ]
    handle = _mock_handle(
        [
            _event(
                1,
                start_child_workflow_execution_initiated_event_attributes=(
                    history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                        workflow_id=mutex_id,
                        workflow_type=common_pb.WorkflowType(name="seizu_configured_workflow_execution"),
                    )
                ),
            ),
            _event(
                2,
                start_child_workflow_execution_failed_event_attributes=(
                    history_pb.StartChildWorkflowExecutionFailedEventAttributes(initiated_event_id=1)
                ),
            ),
        ],
        status=temporalio.client.WorkflowExecutionStatus.RUNNING,
    )
    _mock_client(mocker, executions=executions, handle=handle)

    runs = await temporal_runs.list_workflow_runs(_SQ_ID, limit=10)

    assert len(runs) == 1
    assert runs[0].status == "waiting"


async def test_list_workflow_runs_reports_deduplicated_run_as_skipped(mocker):
    workflow_id = f"seizu-workflow:{_SQ_ID}:manual:deduplicated"
    executions = [
        SimpleNamespace(
            id=workflow_id,
            run_id="run-skipped",
            status=temporalio.client.WorkflowExecutionStatus.COMPLETED,
            start_time=datetime(2024, 1, 1, tzinfo=UTC),
            close_time=datetime(2024, 1, 1, 0, 0, 1, tzinfo=UTC),
            history_length=4,
        )
    ]
    handle = _mock_handle(
        [],
        result={
            "status": "skipped",
            "skipped_reason": "workflow already has a waiting run",
        },
    )
    _mock_client(mocker, executions=executions, handle=handle)

    runs = await temporal_runs.list_workflow_runs(_SQ_ID, limit=10)

    assert len(runs) == 1
    assert runs[0].status == "skipped"
    handle.result.assert_awaited_once()


async def test_list_workflow_runs_reports_partial_failure_from_result_status(mocker):
    workflow_id = f"seizu-workflow:{_SQ_ID}:manual:partial-failure"
    executions = [
        SimpleNamespace(
            id=workflow_id,
            run_id="run-partial",
            status=temporalio.client.WorkflowExecutionStatus.COMPLETED,
            start_time=datetime(2024, 1, 1, tzinfo=UTC),
            close_time=datetime(2024, 1, 1, 0, 0, 1, tzinfo=UTC),
            history_length=4,
        )
    ]
    handle = _mock_handle(
        [],
        result={"status": "completed_with_errors", "version": 1, "activity_results": []},
    )
    _mock_client(mocker, executions=executions, handle=handle)

    runs = await temporal_runs.list_workflow_runs(_SQ_ID, limit=10)

    assert len(runs) == 1
    # A code-defined workflow activity that reported (rather than raised) a
    # partial failure must not be flattened back into a plain "completed".
    assert runs[0].status == "completed_with_errors"


async def test_list_workflow_runs_rejects_unquotable_sq_id(mocker):
    client, _ = _mock_client(mocker)
    assert await temporal_runs.list_workflow_runs('sq" OR WorkflowId="x', limit=10) == []


async def test_list_active_workflow_statuses_uses_one_visibility_query(mocker):
    waiting_id = f"seizu-workflow:{_SQ_ID}:manual:newest"
    running_id = "seizu-workflow:other-workflow:manual:current"
    executions = [
        SimpleNamespace(
            id=waiting_id,
            run_id="run-waiting",
            status=temporalio.client.WorkflowExecutionStatus.RUNNING,
        ),
        SimpleNamespace(
            id=running_id,
            run_id="run-running",
            status=temporalio.client.WorkflowExecutionStatus.RUNNING,
        ),
    ]
    waiting_handle = _mock_handle(
        [
            _event(
                1,
                start_child_workflow_execution_initiated_event_attributes=(
                    history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                        workflow_id=f"seizu-configured-workflow-mutex:{_SQ_ID}",
                        workflow_type=common_pb.WorkflowType(name="seizu_configured_workflow_execution"),
                    )
                ),
            ),
            _event(
                2,
                start_child_workflow_execution_failed_event_attributes=(
                    history_pb.StartChildWorkflowExecutionFailedEventAttributes(initiated_event_id=1)
                ),
            ),
        ],
        status=temporalio.client.WorkflowExecutionStatus.RUNNING,
    )
    running_handle = _mock_handle([], status=temporalio.client.WorkflowExecutionStatus.RUNNING)
    client, captured = _mock_client(mocker, executions=executions)
    client.get_workflow_handle = MagicMock(
        side_effect=lambda workflow_id, run_id: waiting_handle if workflow_id == waiting_id else running_handle
    )

    statuses = await temporal_runs.list_active_workflow_statuses([_SQ_ID, "other-workflow"])

    assert statuses == {_SQ_ID: "waiting", "other-workflow": "running"}
    assert captured["query"] == ('ExecutionStatus = "Running" AND WorkflowId STARTS_WITH "seizu-workflow:"')
    assert captured["limit"] is None


async def test_list_watch_runs_excludes_poll_and_uses_definition_name(mocker):
    actual_id = f"seizu-workflow:{_SQ_ID}:run:2026-07-16T12:00:00Z"
    child_id = f"{actual_id}:stage:1:activity:1:child"
    executions = [
        SimpleNamespace(
            id=actual_id,
            run_id="run-actual",
            status=temporalio.client.WorkflowExecutionStatus.COMPLETED,
            start_time=datetime(2026, 7, 16, 12, tzinfo=UTC),
            close_time=datetime(2026, 7, 16, 13, tzinfo=UTC),
            history_length=24,
        ),
        SimpleNamespace(
            id=child_id,
            run_id="run-child",
            status=temporalio.client.WorkflowExecutionStatus.COMPLETED,
            start_time=datetime(2026, 7, 16, 12, tzinfo=UTC),
            close_time=datetime(2026, 7, 16, 13, tzinfo=UTC),
            history_length=10,
        ),
    ]
    _, captured = _mock_client(mocker, executions=executions)

    runs = await temporal_runs.list_workflow_runs(
        _SQ_ID,
        limit=10,
        configured_name="Critical CVE workflow",
        watch_polling=True,
    )

    assert f'WorkflowId STARTS_WITH "seizu-workflow:{_SQ_ID}:run:"' in captured["query"]
    assert f'WorkflowId STARTS_WITH "seizu-workflow:{_SQ_ID}:manual:"' in captured["query"]
    assert captured["limit"] == 100
    assert len(runs) == 1
    assert runs[0].workflow_name == "Critical CVE workflow"


async def test_list_workflow_runs_unavailable(mocker):
    client = MagicMock()

    def _list_workflows(query, limit=None):
        raise temporalio.service.RPCError("unavailable", temporalio.service.RPCStatusCode.UNAVAILABLE, b"")

    client.list_workflows = _list_workflows
    mocker.patch.object(temporal_runs, "_get_client", new=AsyncMock(return_value=client))
    try:
        await temporal_runs.list_workflow_runs(_SQ_ID, limit=10)
        raise AssertionError("expected TemporalUnavailableError")
    except temporal_runs.TemporalUnavailableError:
        pass


# ---------------------------------------------------------------------------
# get_workflow_run_detail
# ---------------------------------------------------------------------------


async def test_get_workflow_run_detail_rejects_foreign_workflow_id(mocker):
    get_client = mocker.patch.object(temporal_runs, "_get_client", new=AsyncMock())
    detail = await temporal_runs.get_workflow_run_detail("other-sq", _WORKFLOW_ID, "run-1")
    assert detail is None
    get_client.assert_not_awaited()


async def test_get_workflow_run_detail_not_found(mocker):
    handle = MagicMock()
    handle.describe = AsyncMock(
        side_effect=temporalio.service.RPCError("not found", temporalio.service.RPCStatusCode.NOT_FOUND, b"")
    )
    _mock_client(mocker, handle=handle)
    assert await temporal_runs.get_workflow_run_detail(_SQ_ID, _WORKFLOW_ID, "run-x") is None


async def test_get_workflow_run_detail_invalid_run_id(mocker):
    # Temporal rejects a malformed run_id with INVALID_ARGUMENT, not NOT_FOUND.
    handle = MagicMock()
    handle.describe = AsyncMock(
        side_effect=temporalio.service.RPCError(
            "Invalid RunId.", temporalio.service.RPCStatusCode.INVALID_ARGUMENT, b""
        )
    )
    _mock_client(mocker, handle=handle)
    assert await temporal_runs.get_workflow_run_detail(_SQ_ID, _WORKFLOW_ID, "not-a-uuid") is None


async def test_get_workflow_run_detail_activities(mocker):
    events = [
        _event(
            1,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id="1",
                activity_type=common_pb.ActivityType(name="run_repo_report_chat"),
                input=_payloads({"repo": "org/app"}),
                retry_policy=common_pb.RetryPolicy(maximum_attempts=3),
            ),
        ),
        _event(
            2,
            activity_task_started_event_attributes=history_pb.ActivityTaskStartedEventAttributes(
                scheduled_event_id=1,
                attempt=3,
                last_failure=failure_pb.Failure(message="attempt 2 crashed"),
            ),
        ),
        _event(
            3,
            activity_task_completed_event_attributes=history_pb.ActivityTaskCompletedEventAttributes(
                scheduled_event_id=1,
                result=_payloads({"status": "ok"}),
            ),
        ),
        _event(
            4,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id="2",
                activity_type=common_pb.ActivityType(name="run_repo_report_chat"),
                input=_payloads({"repo": "org/other"}),
            ),
        ),
        _event(
            5,
            activity_task_started_event_attributes=history_pb.ActivityTaskStartedEventAttributes(
                scheduled_event_id=4,
                attempt=1,
            ),
        ),
        _event(
            6,
            activity_task_failed_event_attributes=history_pb.ActivityTaskFailedEventAttributes(
                scheduled_event_id=4,
                failure=failure_pb.Failure(
                    message="boom",
                    application_failure_info=failure_pb.ApplicationFailureInfo(type="RuntimeError"),
                    cause=failure_pb.Failure(message="root cause"),
                ),
                retry_state=enums_pb.RetryState.RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED,
            ),
        ),
        _event(
            7,
            workflow_execution_failed_event_attributes=history_pb.WorkflowExecutionFailedEventAttributes(
                failure=failure_pb.Failure(message="workflow failed"),
            ),
        ),
    ]
    handle = _mock_handle(events, status=temporalio.client.WorkflowExecutionStatus.FAILED)
    client, _ = _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, _WORKFLOW_ID, "run-1", include_payload_previews=True)

    assert detail is not None
    client.get_workflow_handle.assert_called_once_with(_WORKFLOW_ID, run_id="run-1")
    assert detail.status == "failed"
    assert detail.workflow_name == "cve_repo_report"
    assert detail.failure == "workflow failed"
    assert len(detail.activities) == 2

    completed, failed = detail.activities
    assert completed.status == "completed"
    assert completed.attempts == 3
    assert completed.maximum_attempts == 3
    assert completed.last_attempt_failure == "attempt 2 crashed"
    assert completed.input_preview == '{"repo": "org/app"}'
    assert completed.result_preview == '{"status": "ok"}'
    assert completed.scheduled_at is not None
    assert completed.closed_at is not None

    assert failed.status == "failed"
    assert failed.attempts == 1
    assert failed.retry_state == "maximum_attempts_reached"
    assert failed.failure == "RuntimeError: boom; caused by: root cause"


async def test_get_workflow_run_detail_surfaces_domain_failure_without_raising(mocker):
    # DependencyRemediationResult (and RepoChatResult/CartographyModuleResult)
    # intentionally catch their own errors and return status="failed" instead
    # of raising, so Temporal alone would mark the activity "completed".
    events = [
        _event(
            1,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id="1",
                activity_type=common_pb.ActivityType(name="run_dependency_remediation"),
            ),
        ),
        _event(
            2,
            activity_task_completed_event_attributes=history_pb.ActivityTaskCompletedEventAttributes(
                scheduled_event_id=1,
                result=_payloads(
                    {
                        "repo": "mappedsky/confidant",
                        "package": "pyasn1",
                        "status": "failed",
                        "error": "Command exited with code 128: permission denied",
                        "output_tail": "...",
                    }
                ),
            ),
        ),
    ]
    handle = _mock_handle(events)
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, _WORKFLOW_ID, "run-1", include_payload_previews=True)

    assert detail is not None
    activity = detail.activities[0]
    assert activity.status == "failed"
    assert activity.failure == "Command exited with code 128: permission denied"
    assert activity.result_preview is not None


async def test_get_workflow_run_detail_surfaces_domain_failure_for_child_workflow(mocker):
    child_id = "seizu-cartography-module:aws"
    events = [
        _event(
            1,
            start_child_workflow_execution_initiated_event_attributes=(
                history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                    workflow_id=child_id,
                    workflow_type=common_pb.WorkflowType(name="cartography_module"),
                )
            ),
        ),
        _event(
            2,
            child_workflow_execution_started_event_attributes=(
                history_pb.ChildWorkflowExecutionStartedEventAttributes(initiated_event_id=1)
            ),
        ),
        _event(
            3,
            child_workflow_execution_completed_event_attributes=(
                history_pb.ChildWorkflowExecutionCompletedEventAttributes(
                    initiated_event_id=1,
                    result=_payloads({"module": "aws", "status": "failed", "output_tail": "boom"}),
                )
            ),
        ),
    ]
    handle = _mock_handle(events)
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, _WORKFLOW_ID, "run-1")

    assert detail is not None
    activity = detail.activities[0]
    assert activity.status == "failed"
    assert activity.failure == "boom"


async def test_domain_failure_ignores_non_failed_status_and_non_dict_values():
    assert temporal_runs._domain_failure({"status": "completed"}) is None
    assert temporal_runs._domain_failure({"status": "completed_with_errors"}) is None
    assert temporal_runs._domain_failure(["not", "a", "dict"]) is None
    assert temporal_runs._domain_failure(None) is None
    assert temporal_runs._domain_failure({"status": "failed"}) == "failed"
    assert temporal_runs._domain_failure({"status": "failed", "error": ""}) == "failed"


async def test_get_workflow_run_detail_folds_child_workflows(mocker):
    child_id = "seizu-cartography-module:aws"
    events = [
        _event(
            1,
            start_child_workflow_execution_initiated_event_attributes=(
                history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                    workflow_id=child_id,
                    workflow_type=common_pb.WorkflowType(name="cartography_module"),
                    input=_payloads({"module": "aws"}),
                )
            ),
        ),
        # The child workflow ID (the per-module mutex) is held by another run:
        # the parent's start fails and it retries after a timer.
        _event(
            2,
            start_child_workflow_execution_failed_event_attributes=(
                history_pb.StartChildWorkflowExecutionFailedEventAttributes(initiated_event_id=1)
            ),
        ),
        _event(
            3,
            start_child_workflow_execution_initiated_event_attributes=(
                history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                    workflow_id=child_id,
                    workflow_type=common_pb.WorkflowType(name="cartography_module"),
                    input=_payloads({"module": "aws"}),
                )
            ),
        ),
        _event(
            4,
            child_workflow_execution_started_event_attributes=(
                history_pb.ChildWorkflowExecutionStartedEventAttributes(initiated_event_id=3)
            ),
        ),
        _event(
            5,
            child_workflow_execution_completed_event_attributes=(
                history_pb.ChildWorkflowExecutionCompletedEventAttributes(
                    initiated_event_id=3,
                    result=_payloads({"module": "aws", "status": "completed"}),
                )
            ),
        ),
        # A second run of the same child id later in the pipeline gets its own
        # record instead of overwriting the closed one.
        _event(
            6,
            start_child_workflow_execution_initiated_event_attributes=(
                history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                    workflow_id=child_id,
                    workflow_type=common_pb.WorkflowType(name="cartography_module"),
                )
            ),
        ),
        _event(
            7,
            child_workflow_execution_started_event_attributes=(
                history_pb.ChildWorkflowExecutionStartedEventAttributes(initiated_event_id=6)
            ),
        ),
        _event(
            8,
            child_workflow_execution_failed_event_attributes=(
                history_pb.ChildWorkflowExecutionFailedEventAttributes(
                    initiated_event_id=6,
                    failure=failure_pb.Failure(
                        message="child failed",
                        cause=failure_pb.Failure(message="cartography aws exited 1"),
                    ),
                )
            ),
        ),
    ]
    workflow_id = f"seizu:cve_repo_report:{_SQ_ID}:2024-01-01T00:00:00+00:00"
    handle = _mock_handle(events)
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, workflow_id, "run-1", include_payload_previews=True)

    assert detail is not None
    assert len(detail.activities) == 2
    archived, failed = detail.activities
    # Blocked start attempts aggregate into one record's attempt count.
    assert archived.activity_id == child_id
    assert archived.activity_type == "cartography_module"
    assert archived.attempts == 2
    assert archived.status == "completed"
    assert archived.last_attempt_failure == "another run of this child workflow is in progress"
    assert archived.input_preview == '{"module": "aws"}'
    assert archived.result_preview == '{"module": "aws", "status": "completed"}'
    assert failed.status == "failed"
    assert "child failed" in failed.failure
    assert "cartography aws exited 1" in failed.failure


async def test_get_workflow_run_detail_reports_mutex_waiting(mocker):
    workflow_id = f"seizu-workflow:{_SQ_ID}:manual:request"
    mutex_id = f"seizu-configured-workflow-mutex:{_SQ_ID}"
    events = [
        _event(
            1,
            start_child_workflow_execution_initiated_event_attributes=(
                history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                    workflow_id=mutex_id,
                    workflow_type=common_pb.WorkflowType(name="seizu_configured_workflow_execution"),
                )
            ),
        ),
        _event(
            2,
            start_child_workflow_execution_failed_event_attributes=(
                history_pb.StartChildWorkflowExecutionFailedEventAttributes(initiated_event_id=1)
            ),
        ),
    ]
    handle = _mock_handle(events, status=temporalio.client.WorkflowExecutionStatus.RUNNING)
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, workflow_id, "run-1")

    assert detail is not None
    assert detail.status == "waiting"
    assert detail.activities[0].status == "waiting"
    assert detail.activities[0].last_attempt_failure == "another run of this child workflow is in progress"


async def test_cancel_waiting_workflow_run(mocker):
    workflow_id = f"seizu-workflow:{_SQ_ID}:manual:request"
    mutex_id = f"seizu-configured-workflow-mutex:{_SQ_ID}"
    handle = _mock_handle(
        [
            _event(
                1,
                start_child_workflow_execution_initiated_event_attributes=(
                    history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                        workflow_id=mutex_id,
                        workflow_type=common_pb.WorkflowType(name="seizu_configured_workflow_execution"),
                    )
                ),
            ),
            _event(
                2,
                start_child_workflow_execution_failed_event_attributes=(
                    history_pb.StartChildWorkflowExecutionFailedEventAttributes(initiated_event_id=1)
                ),
            ),
        ],
        status=temporalio.client.WorkflowExecutionStatus.RUNNING,
    )
    handle.signal = AsyncMock()
    _mock_client(mocker, handle=handle)

    assert await temporal_runs.cancel_waiting_workflow_run(_SQ_ID, workflow_id, "run-1") is True
    handle.signal.assert_awaited_once_with("cancel_waiting")


async def test_cancel_waiting_workflow_run_rejects_running_or_foreign(mocker):
    handle = _mock_handle([], status=temporalio.client.WorkflowExecutionStatus.RUNNING)
    handle.signal = AsyncMock()
    get_client = mocker.patch.object(temporal_runs, "_get_client", new=AsyncMock())

    assert await temporal_runs.cancel_waiting_workflow_run("other", _WORKFLOW_ID, "run-1") is False
    get_client.assert_not_awaited()

    get_client.return_value = MagicMock(get_workflow_handle=MagicMock(return_value=handle))
    assert await temporal_runs.cancel_waiting_workflow_run(_SQ_ID, _WORKFLOW_ID, "run-1") is False
    handle.signal.assert_not_awaited()


async def test_get_workflow_run_detail_includes_serialized_execution_activities(mocker):
    workflow_id = f"seizu-workflow:{_SQ_ID}:manual:request"
    mutex_id = f"seizu-configured-workflow-mutex:{_SQ_ID}"
    parent = _mock_handle(
        [
            _event(
                1,
                start_child_workflow_execution_initiated_event_attributes=(
                    history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                        workflow_id=mutex_id,
                        workflow_type=common_pb.WorkflowType(name="seizu_configured_workflow_execution"),
                    )
                ),
            ),
            _event(
                2,
                child_workflow_execution_started_event_attributes=(
                    history_pb.ChildWorkflowExecutionStartedEventAttributes(
                        initiated_event_id=1,
                        workflow_execution=common_pb.WorkflowExecution(
                            workflow_id=mutex_id,
                            run_id="mutex-run-1",
                        ),
                    )
                ),
            ),
        ],
        status=temporalio.client.WorkflowExecutionStatus.RUNNING,
    )
    nested = _mock_handle(
        [
            _event(
                1,
                activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                    activity_id="stage:1:activity:1:query:query",
                    activity_type=common_pb.ActivityType(name="execute_configured_query"),
                ),
            )
        ],
        status=temporalio.client.WorkflowExecutionStatus.RUNNING,
    )
    client = MagicMock()
    client.get_workflow_handle.side_effect = lambda requested_id, **_kwargs: (
        nested if requested_id == mutex_id else parent
    )
    mocker.patch.object(temporal_runs, "_get_client", new=AsyncMock(return_value=client))

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, workflow_id, "run-1")

    assert detail is not None
    assert [activity.activity_id for activity in detail.activities] == [
        mutex_id,
        "stage:1:activity:1:query:query",
    ]
    assert detail.activities[1].activity_type == "execute_configured_query"


async def test_get_workflow_run_detail_merges_pending(mocker):
    events = [
        _event(
            1,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id="1",
                activity_type=common_pb.ActivityType(name="run_repo_report_chat"),
            ),
        ),
    ]
    import temporalio.api.workflow.v1 as workflow_pb

    info = workflow_pb.PendingActivityInfo(
        activity_id="1",
        state=enums_pb.PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
        attempt=2,
        maximum_attempts=5,
        last_failure=failure_pb.Failure(message="first attempt failed"),
    )
    info.last_started_time.FromDatetime(datetime(2024, 1, 1, 0, 30, 0))
    handle = _mock_handle(
        events,
        status=temporalio.client.WorkflowExecutionStatus.RUNNING,
        pending=[info],
    )
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, _WORKFLOW_ID, "run-1")

    assert detail is not None
    assert detail.status == "running"
    activity = detail.activities[0]
    assert activity.status == "running"
    assert activity.attempts == 2
    assert activity.maximum_attempts == 5
    assert activity.last_attempt_failure == "first attempt failed"
    assert activity.started_at == "2024-01-01T00:30:00+00:00"


async def test_get_workflow_run_detail_without_payload_previews(mocker):
    events = [
        _event(
            1,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id="1",
                activity_type=common_pb.ActivityType(name="run_repo_report_chat"),
                input=_payloads({"repo": "org/app"}),
            ),
        ),
        _event(
            2,
            activity_task_started_event_attributes=history_pb.ActivityTaskStartedEventAttributes(
                scheduled_event_id=1,
                attempt=2,
                last_failure=failure_pb.Failure(message="attempt 1 crashed"),
            ),
        ),
        _event(
            3,
            activity_task_completed_event_attributes=history_pb.ActivityTaskCompletedEventAttributes(
                scheduled_event_id=1,
                result=_payloads({"status": "ok"}),
            ),
        ),
    ]
    handle = _mock_handle(events)
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, _WORKFLOW_ID, "run-1")

    assert detail is not None
    activity = detail.activities[0]
    # Status/attempt/failure detail is kept; payload previews are omitted.
    assert activity.status == "completed"
    assert activity.attempts == 2
    assert activity.last_attempt_failure == "attempt 1 crashed"
    assert activity.input_preview is None
    assert activity.result_preview is None


async def test_get_workflow_run_detail_terminal_event_variants(mocker):
    child_ids = ["child-timeout", "child-canceled", "child-terminated"]
    events = [
        _event(
            1,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id="timed", activity_type=common_pb.ActivityType(name="task")
            ),
        ),
        _event(
            2,
            activity_task_timed_out_event_attributes=history_pb.ActivityTaskTimedOutEventAttributes(
                scheduled_event_id=1,
                failure=failure_pb.Failure(message="late"),
                retry_state=enums_pb.RetryState.RETRY_STATE_TIMEOUT,
            ),
        ),
        _event(
            3,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id="canceled", activity_type=common_pb.ActivityType(name="task")
            ),
        ),
        _event(
            4,
            activity_task_cancel_requested_event_attributes=history_pb.ActivityTaskCancelRequestedEventAttributes(
                scheduled_event_id=3
            ),
        ),
        _event(
            5,
            activity_task_canceled_event_attributes=history_pb.ActivityTaskCanceledEventAttributes(
                scheduled_event_id=3
            ),
        ),
    ]
    event_id = 6
    terminal_attrs = [
        (
            "child_workflow_execution_timed_out_event_attributes",
            history_pb.ChildWorkflowExecutionTimedOutEventAttributes,
        ),
        (
            "child_workflow_execution_canceled_event_attributes",
            history_pb.ChildWorkflowExecutionCanceledEventAttributes,
        ),
        (
            "child_workflow_execution_terminated_event_attributes",
            history_pb.ChildWorkflowExecutionTerminatedEventAttributes,
        ),
    ]
    for child_id, (field, attr_type) in zip(child_ids, terminal_attrs, strict=True):
        initiated_id = event_id
        events.append(
            _event(
                initiated_id,
                start_child_workflow_execution_initiated_event_attributes=(
                    history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                        workflow_id=child_id,
                        workflow_type=common_pb.WorkflowType(name="child"),
                    )
                ),
            )
        )
        events.append(_event(event_id + 1, **{field: attr_type(initiated_event_id=initiated_id)}))
        event_id += 2
    events.append(
        _event(
            event_id,
            workflow_execution_terminated_event_attributes=history_pb.WorkflowExecutionTerminatedEventAttributes(
                reason="stopped"
            ),
        )
    )
    handle = _mock_handle(events, status=temporalio.client.WorkflowExecutionStatus.TERMINATED)
    _mock_client(mocker, handle=handle)
    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, _WORKFLOW_ID, "run-1")
    assert detail is not None
    assert detail.failure == "stopped"
    statuses = {activity.activity_id: activity.status for activity in detail.activities}
    assert statuses == {
        "timed": "timed_out",
        "canceled": "canceled",
        "child-timeout": "timed_out",
        "child-canceled": "canceled",
        "child-terminated": "terminated",
    }


async def test_payload_preview_truncates_and_survives_garbage():
    big = temporal_runs._payload_preview(_payloads({"x": "y" * 5000}).payloads)
    assert big is not None
    assert len(big) == temporal_runs.PAYLOAD_PREVIEW_MAX_CHARS + 1
    assert big.endswith("…")

    garbage = common_pb.Payload(metadata={"encoding": b"json/plain"}, data=b"\xff not json")
    assert temporal_runs._payload_preview([garbage]) == "<undecodable payload>"

    assert temporal_runs._payload_preview([]) is None


def _partial_failure_events():
    return [
        _event(
            1,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id="stage:2:activity:1:scan:normalize_output",
                activity_type=common_pb.ActivityType(name="normalize_code_workflow_output"),
            ),
        ),
        _event(
            2,
            activity_task_completed_event_attributes=history_pb.ActivityTaskCompletedEventAttributes(
                scheduled_event_id=1,
                result=_payloads(
                    {
                        "output_id": "scan",
                        "value": {"images": [{"image": "internal.example/app", "status": "refused", "error": "no"}]},
                        "metadata": {"status": "completed_with_errors", "workflow": "trivy_image_scan"},
                    }
                ),
            ),
        ),
    ]


async def test_get_workflow_run_detail_lists_errors_of_a_run_completed_with_errors(mocker):
    workflow_id = f"seizu-workflow:{_SQ_ID}:manual:request"
    handle = _mock_handle(_partial_failure_events(), result={"status": "completed_with_errors"})
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, workflow_id, "run-1", include_payload_previews=True)

    assert detail is not None
    assert detail.status == "completed_with_errors"
    # The step that caused it says so, rather than "completed".
    assert detail.activities[0].status == "completed_with_errors"
    assert detail.error_count == 1
    [group] = detail.errors
    assert (group.stage, group.output, group.message) == (2, "scan", "no")
    assert group.items[0].item == "internal.example/app"


async def test_get_workflow_run_detail_withholds_result_errors_from_readers(mocker):
    workflow_id = f"seizu-workflow:{_SQ_ID}:manual:request"
    handle = _mock_handle(_partial_failure_events(), result={"status": "completed_with_errors"})
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, workflow_id, "run-1")

    assert detail is not None
    assert (detail.errors, detail.error_count, detail.errors_withheld) == ([], 1, 1)
    assert "internal.example" not in detail.model_dump_json()


async def test_get_workflow_run_detail_leaves_out_failures_a_step_handled_itself(mocker):
    child_id = f"seizu-configured-workflow-mutex:{_SQ_ID}:stage:2:activity:1:scan:trivy_image_scan"
    parent = _mock_handle(
        [
            _event(
                1,
                start_child_workflow_execution_initiated_event_attributes=(
                    history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                        workflow_id=child_id, workflow_type=common_pb.WorkflowType(name="trivy_image_scan")
                    )
                ),
            ),
            _event(
                2,
                child_workflow_execution_started_event_attributes=(
                    history_pb.ChildWorkflowExecutionStartedEventAttributes(
                        initiated_event_id=1,
                        workflow_execution=common_pb.WorkflowExecution(workflow_id=child_id, run_id="child-run"),
                    )
                ),
            ),
        ],
        result={"status": "completed"},
    )
    child = _mock_handle(
        [
            _event(
                1,
                activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                    activity_id="2", activity_type=common_pb.ActivityType(name="scan_container_image")
                ),
            ),
            _event(
                2,
                activity_task_failed_event_attributes=history_pb.ActivityTaskFailedEventAttributes(
                    scheduled_event_id=1, failure=failure_pb.Failure(message="retried in a later batch")
                ),
            ),
        ]
    )
    client = MagicMock()
    client.get_workflow_handle.side_effect = lambda requested_id, **_: child if requested_id == child_id else parent
    mocker.patch.object(temporal_runs, "_get_client", new=AsyncMock(return_value=client))

    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, f"seizu-workflow:{_SQ_ID}:manual:request", "run-1")

    assert detail is not None
    assert [(activity.activity_type, activity.status) for activity in detail.activities] == [
        ("trivy_image_scan", "running"),
        ("scan_container_image", "failed"),
    ]
    assert detail.error_count == 0


def _failed_activity(event_id, activity_id, message, cause):
    return [
        _event(
            event_id,
            activity_task_scheduled_event_attributes=history_pb.ActivityTaskScheduledEventAttributes(
                activity_id=activity_id, activity_type=common_pb.ActivityType(name="execute_configured_query")
            ),
        ),
        _event(
            event_id + 1,
            activity_task_failed_event_attributes=history_pb.ActivityTaskFailedEventAttributes(
                scheduled_event_id=event_id,
                failure=failure_pb.Failure(message=message, cause=failure_pb.Failure(message=cause)),
            ),
        ),
    ]


async def _failed_run_detail(mocker, stages_failure):
    """A run whose stages, in the child that holds the lock, end with this failure."""
    mutex_id = f"seizu-configured-workflow-mutex:{_SQ_ID}"
    execution = common_pb.WorkflowExecution(workflow_id=mutex_id, run_id="mutex-run")
    parent = _mock_handle(
        [
            _event(
                1,
                start_child_workflow_execution_initiated_event_attributes=(
                    history_pb.StartChildWorkflowExecutionInitiatedEventAttributes(
                        workflow_id=mutex_id,
                        workflow_type=common_pb.WorkflowType(name="seizu_configured_workflow_execution"),
                    )
                ),
            ),
            _event(
                2,
                child_workflow_execution_started_event_attributes=history_pb.ChildWorkflowExecutionStartedEventAttributes(
                    initiated_event_id=1, workflow_execution=execution
                ),
            ),
            _event(
                3,
                child_workflow_execution_failed_event_attributes=history_pb.ChildWorkflowExecutionFailedEventAttributes(
                    initiated_event_id=1, failure=stages_failure
                ),
            ),
            _event(
                4,
                workflow_execution_failed_event_attributes=history_pb.WorkflowExecutionFailedEventAttributes(
                    failure=failure_pb.Failure(
                        message="Child Workflow execution failed",
                        cause=stages_failure,
                        child_workflow_execution_failure_info=failure_pb.ChildWorkflowExecutionFailureInfo(
                            workflow_execution=execution
                        ),
                    )
                ),
            ),
        ],
        status=temporalio.client.WorkflowExecutionStatus.FAILED,
    )
    stages = _mock_handle(
        [
            *_failed_activity(1, "stage:1:activity:1:a:query", "first", "shared cause"),
            *_failed_activity(3, "stage:1:activity:2:b:query", "second", "shared cause"),
            _event(
                5,
                workflow_execution_failed_event_attributes=history_pb.WorkflowExecutionFailedEventAttributes(
                    failure=stages_failure
                ),
            ),
        ]
    )
    client = MagicMock()
    client.get_workflow_handle.side_effect = lambda requested_id, **_: stages if requested_id == mutex_id else parent
    mocker.patch.object(temporal_runs, "_get_client", new=AsyncMock(return_value=client))
    detail = await temporal_runs.get_workflow_run_detail(_SQ_ID, f"seizu-workflow:{_SQ_ID}:manual:request", "run-1")
    assert detail is not None
    return detail


async def test_get_workflow_run_detail_folds_the_run_failure_into_the_activity_it_names(mocker):
    failure = failure_pb.Failure(
        message="Activity task failed",
        cause=failure_pb.Failure(message="first", cause=failure_pb.Failure(message="shared cause")),
        activity_failure_info=failure_pb.ActivityFailureInfo(activity_id="stage:1:activity:1:a:query"),
    )
    detail = await _failed_run_detail(mocker, failure)
    assert [group.message for group in detail.errors] == [
        "first; caused by: shared cause",
        "second; caused by: shared cause",
    ]


async def test_get_workflow_run_detail_keeps_a_run_failure_that_only_shares_a_cause(mocker):
    failure = failure_pb.Failure(message="the end", cause=failure_pb.Failure(message="shared cause"))
    detail = await _failed_run_detail(mocker, failure)
    assert detail.error_count == 3
    assert detail.errors[0].activity == "run"
    assert "the end" in detail.errors[0].message


async def test_get_workflow_run_detail_counts_errors_cut_from_a_list_output(mocker):
    rows = [{"name": "ok", "status": "completed"}, *({"name": n, "status": "failed", "error": "no"} for n in "ab")]
    events = _partial_failure_events()
    scheduled = events[0].activity_task_scheduled_event_attributes
    scheduled.input.CopyFrom(_payloads({"workflow_name": "not_installed", "output_id": "scan", "value": rows}))
    metadata = {"status": "completed_with_errors", "workflow": "not_installed", "truncated": True}
    events[1].activity_task_completed_event_attributes.result.CopyFrom(
        _payloads({"output_id": "scan", "value": rows[:1], "metadata": metadata})
    )
    handle = _mock_handle(events, result={"status": "completed_with_errors"})
    _mock_client(mocker, handle=handle)

    detail = await temporal_runs.get_workflow_run_detail(
        _SQ_ID, f"seizu-workflow:{_SQ_ID}:manual:request", "run-1", include_payload_previews=True
    )
    assert detail is not None
    assert detail.error_count == 2
    assert [entry.item for entry in detail.errors[0].items] == ["a", "b"]
