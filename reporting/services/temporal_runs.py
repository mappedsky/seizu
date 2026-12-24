"""Read-only Temporal visibility/history lookups for scheduled query runs.

Workflow IDs started by the removed temporal action were
``seizu:{workflow}:{sq_id}:{ts}``, so historical runs for a scheduled query
are found with ``WorkflowId STARTS_WITH`` visibility queries —
no extra bookkeeping in the report store. Run details come from the workflow's
event history: each activity execution is folded into a single
``WorkflowRunActivity`` carrying status, final attempt count (Temporal writes
one ActivityTaskStarted event with the final attempt number), retry/failure
detail, and truncated input/result previews. Child workflow executions (e.g.
cartography_module runs, whose fixed workflow IDs serve as per-module
mutexes) fold into the same record shape, with repeated blocked start
attempts aggregated as a "waiting" state.

``temporalio`` is imported lazily inside functions so the web process only
pays for it when the endpoints are actually used.
"""

import asyncio
import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from reporting import settings
from reporting.schema.report_config import (
    WorkflowRunActivity,
    WorkflowRunDetail,
    WorkflowRunSummary,
)
from reporting.services import workflow_run_errors
from reporting.temporal_workflows import WorkflowErrors, workflow_registry
from reporting.temporal_workflows.shared import STATUS_COMPLETED_WITH_ERRORS

if TYPE_CHECKING:
    import temporalio.api.common.v1
    import temporalio.api.enums.v1
    import temporalio.api.failure.v1
    import temporalio.client

logger = logging.getLogger(__name__)

# Truncation cap for activity input/result previews (post-JSON-encoding).
PAYLOAD_PREVIEW_MAX_CHARS = 2048
# Failure cause chains are summarized to at most this many levels.
_FAILURE_CAUSE_DEPTH = 4

_ENUM_PREFIXES = (
    "WORKFLOW_EXECUTION_STATUS_",
    "PENDING_ACTIVITY_STATE_",
    "RETRY_STATE_",
)
_SCHEDULE_TIME_RE = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z"
_CONFIGURED_WORKFLOW_MUTEX_ID_PREFIX = "seizu-configured-workflow-mutex:"
_NORMALIZE_ACTIVITY = "normalize_code_workflow_output"
_CONFIGURED_RESULT_STATUSES = frozenset(("completed", "completed_with_errors", "skipped", "canceled"))


class TemporalUnavailableError(Exception):
    """Temporal could not be reached (connection or availability failure)."""


_client: "temporalio.client.Client | None" = None
_client_lock = asyncio.Lock()


async def _get_client() -> "temporalio.client.Client":
    import temporalio.client

    global _client
    if _client is None:
        async with _client_lock:
            if _client is None:
                try:
                    _client = await temporalio.client.Client.connect(
                        settings.TEMPORAL_ADDRESS,
                        namespace=settings.TEMPORAL_NAMESPACE,
                    )
                except Exception as exc:
                    raise TemporalUnavailableError(str(exc)) from exc
    return _client


def workflow_id_matches(sq_id: str, workflow_id: str) -> bool:
    """True when the workflow id was minted for this scheduled query.

    The workflow-name segment must be a registered workflow — the same name
    set the run listing queries — so detail reads can never reach beyond the
    surface the list exposes.
    """
    configured_id = f"seizu-workflow:{sq_id}"
    if workflow_id == configured_id:
        return True
    if workflow_id.startswith(f"{configured_id}:manual:"):
        suffix = workflow_id.removeprefix(f"{configured_id}:manual:")
        return bool(suffix) and ":stage:" not in suffix and ":activity:" not in suffix
    if workflow_id.startswith(f"{configured_id}:trigger:"):
        suffix = workflow_id.removeprefix(f"{configured_id}:trigger:")
        return bool(suffix) and ":stage:" not in suffix and ":activity:" not in suffix
    if re.fullmatch(rf"{re.escape(configured_id)}:run:{_SCHEDULE_TIME_RE}", workflow_id):
        return True
    # Temporal Schedule actions append the nominal schedule time to the
    # configured workflow ID. Keep this strict so child workflow IDs (which
    # append ``:activity:...``) and similarly prefixed definitions cannot be
    # used to escape the run-detail authorization boundary.
    if re.fullmatch(
        rf"{re.escape(configured_id)}-{_SCHEDULE_TIME_RE}",
        workflow_id,
    ):
        return True
    parts = workflow_id.split(":", 3)
    return len(parts) == 4 and parts[0] == "seizu" and parts[1] in workflow_registry() and parts[2] == sq_id


def _workflow_name(workflow_id: str, configured_name: str | None = None) -> str:
    if workflow_id.startswith("seizu-workflow:"):
        return configured_name or "configured"
    return workflow_id.split(":", 3)[1]


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _enum_label(name: str) -> str:
    for prefix in _ENUM_PREFIXES:
        name = name.removeprefix(prefix)
    return name.lower()


def _status_name(status: Any) -> str:
    return _enum_label(status.name) if status is not None else "unknown"


async def _configured_workflow_result_status(handle: Any) -> str | None:
    """Return a configured workflow's application-level terminal status.

    Temporal marks any normally returned result as completed, including runs
    the workflow deliberately skipped because the waiting slot was occupied.
    Read the small terminal result so the API can distinguish those outcomes.
    Older or undecodable results retain Temporal's visibility status.
    """

    try:
        result = await handle.result()
    except Exception as exc:
        logger.debug("Could not decode configured workflow result status: %s", exc)
        return None
    status = result.get("status") if isinstance(result, dict) else getattr(result, "status", None)
    return status if status in _CONFIGURED_RESULT_STATUSES else None


def _isoformat(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _event_time(event: Any) -> str | None:
    if not event.HasField("event_time"):
        return None
    return event.event_time.ToDatetime(tzinfo=UTC).isoformat()


def _failure_summary(failure: "temporalio.api.failure.v1.Failure | None") -> str | None:
    if failure is None:
        return None
    parts: list[str] = []
    current: Any = failure
    for _ in range(_FAILURE_CAUSE_DEPTH):
        message = current.message or "unknown failure"
        error_type = (
            current.application_failure_info.type
            if current.HasField("application_failure_info") and current.application_failure_info.type
            else None
        )
        part = f"{error_type}: {message}" if error_type else message
        # An exception raised from itself, or wrapped as is, says nothing new.
        if part not in parts:
            parts.append(part)
        if not current.HasField("cause"):
            break
        current = current.cause
    return "; caused by: ".join(parts) or None


_UNDECODABLE = object()


def _decode_result(payloads: "Iterable[temporalio.api.common.v1.Payload]") -> Any:
    """Decode a completed activity/child-workflow result, or ``_UNDECODABLE``."""
    import temporalio.converter

    items = list(payloads)
    if not items:
        return None
    try:
        values = temporalio.converter.DataConverter.default.payload_converter.from_payloads(items)
    except Exception:
        return _UNDECODABLE
    return values[0] if len(values) == 1 else values


def _render_preview(value: Any) -> str | None:
    if value is None:
        return None
    if value is _UNDECODABLE:
        return "<undecodable payload>"
    rendered = json.dumps(value, default=str)
    if len(rendered) > PAYLOAD_PREVIEW_MAX_CHARS:
        rendered = rendered[:PAYLOAD_PREVIEW_MAX_CHARS] + "…"
    return rendered


def _payload_preview(payloads: "Iterable[temporalio.api.common.v1.Payload]") -> str | None:
    return _render_preview(_decode_result(payloads))


def _domain_failure(value: Any) -> str | None:
    """Surface a domain-level failure a result carries without ever raising.

    Several code-workflow result dataclasses (``DependencyRemediationResult``,
    ``RepoChatResult``, ``CartographyModuleResult``, ...) intentionally catch
    their own errors and return ``status="failed"`` instead of raising, so
    that one bad item doesn't fail/retry the whole activity or duplicate side
    effects (e.g. PRs). Temporal only sees a normal return in that case, so
    history events alone would always mark the activity "completed". These
    result shapes are the only ones with a bare top-level ``status`` field
    (wrapper types like ``ConfiguredActivityOutput`` nest it under
    ``metadata``), so this can't misfire on arbitrary query-result rows.
    """
    if not isinstance(value, dict) or value.get("status") != "failed":
        return None
    error = value.get("error") or value.get("output_tail")
    return error if isinstance(error, str) and error else "failed"


async def list_workflow_runs(
    sq_id: str,
    limit: int,
    *,
    configured_name: str | None = None,
    watch_polling: bool = False,
) -> list[WorkflowRunSummary]:
    """Return the most recent workflow runs started for a scheduled query.

    Visibility results come back StartTime-descending, so the first ``limit``
    executions are the latest runs across every registered workflow name.
    """
    import temporalio.service

    if '"' in sq_id or "\\" in sq_id:
        return []
    prefixes = [f"seizu:{name}:{sq_id}:" for name in sorted(workflow_registry())]
    if watch_polling:
        # Watch schedules now use a separate poll workflow. Only its triggered
        # child has the :run: prefix, so poll executions never enter this list.
        prefixes.extend(
            (
                f"seizu-workflow:{sq_id}:run:",
                f"seizu-workflow:{sq_id}:manual:",
            )
        )
    else:
        prefixes.append(f"seizu-workflow:{sq_id}")
    query = " OR ".join(f"WorkflowId STARTS_WITH {_quote(prefix)}" for prefix in prefixes)
    client = await _get_client()
    runs: list[WorkflowRunSummary] = []
    completed_configured: list[tuple[WorkflowRunSummary, Any]] = []
    # Triggered configured runs may own child workflow IDs beneath the same
    # prefix. Read extra visibility candidates so those filtered children do
    # not crowd top-level runs out of the requested page.
    visibility_limit = min(limit * 10, 500) if watch_polling else limit
    try:
        async for execution in client.list_workflows(query, limit=visibility_limit):
            if not workflow_id_matches(sq_id, execution.id):
                continue
            status = _status_name(execution.status)
            if status == "running":
                handle = client.get_workflow_handle(execution.id, run_id=execution.run_id)
                if await _is_waiting_for_workflow_mutex(handle):
                    status = "waiting"
            run = WorkflowRunSummary(
                workflow_id=execution.id,
                run_id=execution.run_id,
                workflow_name=_workflow_name(execution.id, configured_name),
                status=status,
                start_time=_isoformat(execution.start_time),
                close_time=_isoformat(execution.close_time),
                history_length=execution.history_length,
            )
            runs.append(run)
            if status == "completed" and execution.id.startswith("seizu-workflow:"):
                completed_configured.append((run, client.get_workflow_handle(execution.id, run_id=execution.run_id)))
            if len(runs) >= limit:
                break
        result_statuses = await asyncio.gather(
            *(_configured_workflow_result_status(handle) for _, handle in completed_configured)
        )
        for (run, _), result_status in zip(completed_configured, result_statuses, strict=True):
            run.status = result_status or run.status
    except temporalio.service.RPCError as exc:
        _raise_if_unavailable(exc)
        raise
    return runs


async def list_active_workflow_statuses(workflow_ids: Iterable[str]) -> dict[str, str]:
    """Return the newest active Temporal status for each configured workflow.

    A single visibility query keeps the workflows list from issuing one
    Temporal request per row. Visibility is StartTime-descending, matching the
    run-detail view's choice when overlapping executions are active.
    """

    candidates = tuple(dict.fromkeys(workflow_ids))
    if not candidates:
        return {}

    import temporalio.service

    client = await _get_client()
    statuses: dict[str, str] = {}
    query = 'ExecutionStatus = "Running" AND WorkflowId STARTS_WITH "seizu-workflow:"'
    try:
        async for execution in client.list_workflows(query):
            workflow_id = next(
                (
                    candidate
                    for candidate in candidates
                    if candidate not in statuses and workflow_id_matches(candidate, execution.id)
                ),
                None,
            )
            if workflow_id is None:
                continue
            status = _status_name(execution.status)
            if status == "running":
                handle = client.get_workflow_handle(execution.id, run_id=execution.run_id)
                if await _is_waiting_for_workflow_mutex(handle):
                    status = "waiting"
            statuses[workflow_id] = status
            if len(statuses) == len(candidates):
                break
    except temporalio.service.RPCError as exc:
        _raise_if_unavailable(exc)
        raise
    return statuses


async def get_workflow_run_detail(
    sq_id: str,
    workflow_id: str,
    run_id: str,
    *,
    include_payload_previews: bool = False,
    configured_name: str | None = None,
) -> WorkflowRunDetail | None:
    """Return one run's activity breakdown, or None when it doesn't exist.

    Refuses (as not-found) any workflow id that wasn't minted for this
    scheduled query by a registered workflow, so the endpoint can't be used
    to read arbitrary workflows in the namespace.

    Payload previews, and the errors activities report in their results, are
    omitted by default because they carry query-result rows and activity outputs.
    Callers must opt in only after applying the stronger permission check appropriate to their API surface.
    """
    import temporalio.service

    if not workflow_id_matches(sq_id, workflow_id):
        return None
    client = await _get_client()
    handle = client.get_workflow_handle(workflow_id, run_id=run_id)
    try:
        description = await handle.describe()
        history = await _collect_activities(handle, include_payload_previews=include_payload_previews)
    except temporalio.service.RPCError as exc:
        # INVALID_ARGUMENT covers malformed client-supplied ids (e.g. a run_id
        # that isn't a UUID) — same not-found semantics for this endpoint.
        if exc.status in (
            temporalio.service.RPCStatusCode.NOT_FOUND,
            temporalio.service.RPCStatusCode.INVALID_ARGUMENT,
        ):
            return None
        _raise_if_unavailable(exc)
        raise
    activities = history.activities
    _merge_pending_activities(activities, description.raw_description.pending_activities)
    status = _status_name(description.status)
    if status == "running" and any(activity.status == "waiting" for activity in activities.values()):
        status = "waiting"
    elif status == "completed" and workflow_id.startswith("seizu-workflow:"):
        status = await _configured_workflow_result_status(handle) or status
    errors = workflow_run_errors.summarize_run_errors(
        [activity for key, activity in activities.items() if key not in history.inside_steps],
        history.result_errors,
        run_status=status,
        run_failure=history.failure,
        failed_by=history.failed_by,
        include_results=include_payload_previews,
    )
    return WorkflowRunDetail(
        workflow_id=workflow_id,
        run_id=description.run_id,
        workflow_name=_workflow_name(workflow_id, configured_name),
        status=status,
        start_time=_isoformat(description.start_time),
        close_time=_isoformat(description.close_time),
        failure=history.failure,
        activities=list(activities.values()),
        errors=errors.groups,
        error_count=errors.total,
        errors_omitted=errors.omitted,
        errors_withheld=errors.withheld,
    )


async def cancel_waiting_workflow_run(
    sq_id: str,
    workflow_id: str,
    run_id: str,
) -> bool:
    """Cancel a run only while it is waiting for the workflow mutex.

    Returns False for a foreign/missing run or one that is no longer waiting.
    The history check intentionally happens immediately before the cancellation
    signal so this endpoint cannot be used as a general running-workflow stop.
    """

    import temporalio.service

    if not workflow_id_matches(sq_id, workflow_id):
        return False
    client = await _get_client()
    handle = client.get_workflow_handle(workflow_id, run_id=run_id)
    try:
        description = await handle.describe()
        if _status_name(description.status) != "running" or not await _is_waiting_for_workflow_mutex(handle):
            return False
        await handle.signal("cancel_waiting")
    except temporalio.service.RPCError as exc:
        if exc.status in (
            temporalio.service.RPCStatusCode.NOT_FOUND,
            temporalio.service.RPCStatusCode.INVALID_ARGUMENT,
        ):
            return False
        _raise_if_unavailable(exc)
        raise
    return True


def _raise_if_unavailable(exc: Any) -> None:
    import temporalio.service

    if exc.status in (
        temporalio.service.RPCStatusCode.UNAVAILABLE,
        temporalio.service.RPCStatusCode.DEADLINE_EXCEEDED,
    ):
        raise TemporalUnavailableError(str(exc)) from exc


async def _is_waiting_for_workflow_mutex(handle: "temporalio.client.WorkflowHandle[Any, Any]") -> bool:
    """Return whether the latest mutex-child start attempt is blocked."""

    mutex_attempts: set[int] = set()
    waiting = False
    async for event in handle.fetch_history_events():
        if event.HasField("start_child_workflow_execution_initiated_event_attributes"):
            initiated = event.start_child_workflow_execution_initiated_event_attributes
            if initiated.workflow_id.startswith(_CONFIGURED_WORKFLOW_MUTEX_ID_PREFIX):
                mutex_attempts.add(event.event_id)
        elif event.HasField("start_child_workflow_execution_failed_event_attributes"):
            failed_start = event.start_child_workflow_execution_failed_event_attributes
            if failed_start.initiated_event_id in mutex_attempts:
                waiting = True
        elif event.HasField("child_workflow_execution_started_event_attributes"):
            started = event.child_workflow_execution_started_event_attributes
            if started.initiated_event_id in mutex_attempts:
                waiting = False
    return waiting


@dataclass
class _RunHistory:
    """What a run's event history says, with that of the child running its stages."""

    activities: dict[str, WorkflowRunActivity] = field(default_factory=dict)
    # The run's own failure, and the activity or child workflow it came from, if any.
    failure: str | None = None
    failed_by: WorkflowRunActivity | None = None
    # Errors read from the results of activities that completed with errors, by activity id.
    result_errors: dict[str, WorkflowErrors] = field(default_factory=dict)
    # Keys of activities a stage's own child workflow ran. That child decides whether
    # their failures matter, and reports those that do in its result.
    inside_steps: set[str] = field(default_factory=set)


async def _collect_activities(
    handle: "temporalio.client.WorkflowHandle[Any, Any]",
    *,
    include_payload_previews: bool,
) -> _RunHistory:
    """Fold history events into per-activity records keyed by activity id.

    Close events reference their ActivityTaskScheduled event id, so a scheduled
    event id → activity id map bridges the two.
    """
    activities: dict[str, WorkflowRunActivity] = {}
    scheduled_event_activity: dict[int, str] = {}
    workflow_failure: str | None = None
    result_errors: dict[str, WorkflowErrors] = {}
    inside_steps: set[str] = set()
    failed_by: WorkflowRunActivity | None = None
    # What each normalize activity was given. Its own result can be cut short.
    normalize_inputs: dict[str, Any] = {}
    # Child workflow executions (e.g. cartography_module runs) fold into the
    # same record shape. Repeated start attempts against a taken child
    # workflow ID (the per-module mutex wait) aggregate into one record, and a
    # fresh record starts once the previous execution for that ID is terminal.
    child_records: dict[str, WorkflowRunActivity] = {}  # child workflow id → open record
    initiated_event_child: dict[int, str] = {}
    mutex_execution: tuple[str, str] | None = None
    _CHILD_TERMINAL = ("completed", "failed", "timed_out", "canceled", "terminated")

    def _for_scheduled_event(event_id: int) -> WorkflowRunActivity | None:
        activity_id = scheduled_event_activity.get(event_id)
        return activities.get(activity_id) if activity_id is not None else None

    def _for_initiated_event(event_id: int) -> WorkflowRunActivity | None:
        child_id = initiated_event_child.get(event_id)
        return child_records.get(child_id) if child_id is not None else None

    async for event in handle.fetch_history_events():
        if event.HasField("activity_task_scheduled_event_attributes"):
            attrs = event.activity_task_scheduled_event_attributes
            scheduled_event_activity[event.event_id] = attrs.activity_id
            activities[attrs.activity_id] = WorkflowRunActivity(
                activity_id=attrs.activity_id,
                activity_type=attrs.activity_type.name,
                status="scheduled",
                maximum_attempts=(attrs.retry_policy.maximum_attempts if attrs.HasField("retry_policy") else None),
                scheduled_at=_event_time(event),
                input_preview=(
                    _payload_preview(attrs.input.payloads if attrs.HasField("input") else [])
                    if include_payload_previews
                    else None
                ),
            )
            if attrs.activity_type.name == _NORMALIZE_ACTIVITY:
                normalize_inputs[attrs.activity_id] = attrs.input.payloads
        elif event.HasField("activity_task_started_event_attributes"):
            started = event.activity_task_started_event_attributes
            activity = _for_scheduled_event(started.scheduled_event_id)
            if activity is not None:
                activity.status = "running"
                activity.attempts = started.attempt
                activity.started_at = _event_time(event)
                if started.HasField("last_failure"):
                    activity.last_attempt_failure = _failure_summary(started.last_failure)
        elif event.HasField("activity_task_completed_event_attributes"):
            completed = event.activity_task_completed_event_attributes
            activity = _for_scheduled_event(completed.scheduled_event_id)
            if activity is not None:
                result_value = _decode_result(completed.result.payloads if completed.HasField("result") else [])
                domain_failure = _domain_failure(result_value)
                activity.status = "failed" if domain_failure else "completed"
                activity.closed_at = _event_time(event)
                if domain_failure:
                    activity.failure = domain_failure
                elif workflow_run_errors.is_partial_failure(result_value):
                    activity.status = STATUS_COMPLETED_WITH_ERRORS
                    if result_value["metadata"].get("truncated"):
                        request = _decode_result(normalize_inputs.get(activity.activity_id, ()))
                        if isinstance(request, dict) and "value" in request:
                            result_value = {**result_value, "value": request["value"]}
                    result_errors[activity.activity_id] = workflow_run_errors.result_errors(result_value)
                if include_payload_previews:
                    activity.result_preview = _render_preview(result_value)
        elif event.HasField("activity_task_failed_event_attributes"):
            failed = event.activity_task_failed_event_attributes
            activity = _for_scheduled_event(failed.scheduled_event_id)
            if activity is not None:
                activity.status = "failed"
                activity.closed_at = _event_time(event)
                activity.failure = _failure_summary(failed.failure if failed.HasField("failure") else None)
                activity.retry_state = _retry_state_label(failed.retry_state)
        elif event.HasField("activity_task_timed_out_event_attributes"):
            timed_out = event.activity_task_timed_out_event_attributes
            activity = _for_scheduled_event(timed_out.scheduled_event_id)
            if activity is not None:
                activity.status = "timed_out"
                activity.closed_at = _event_time(event)
                activity.failure = _failure_summary(timed_out.failure if timed_out.HasField("failure") else None)
                activity.retry_state = _retry_state_label(timed_out.retry_state)
        elif event.HasField("activity_task_canceled_event_attributes"):
            canceled = event.activity_task_canceled_event_attributes
            activity = _for_scheduled_event(canceled.scheduled_event_id)
            if activity is not None:
                activity.status = "canceled"
                activity.closed_at = _event_time(event)
        elif event.HasField("activity_task_cancel_requested_event_attributes"):
            cancel_requested = event.activity_task_cancel_requested_event_attributes
            activity = _for_scheduled_event(cancel_requested.scheduled_event_id)
            if activity is not None:
                activity.status = "cancel_requested"
        elif event.HasField("start_child_workflow_execution_initiated_event_attributes"):
            initiated = event.start_child_workflow_execution_initiated_event_attributes
            initiated_event_child[event.event_id] = initiated.workflow_id
            record = child_records.get(initiated.workflow_id)
            if record is not None and record.status not in _CHILD_TERMINAL:
                # A retry of the same start (mutex wait): fold into the record.
                record.attempts += 1
            else:
                if record is not None:
                    # Same child id run again later (e.g. one module in two
                    # sequential stages): archive the closed record.
                    activities[f"{initiated.workflow_id}#{event.event_id}"] = activities.pop(initiated.workflow_id)
                record = WorkflowRunActivity(
                    activity_id=initiated.workflow_id,
                    activity_type=initiated.workflow_type.name,
                    status="scheduled",
                    scheduled_at=_event_time(event),
                    input_preview=(
                        _payload_preview(initiated.input.payloads if initiated.HasField("input") else [])
                        if include_payload_previews
                        else None
                    ),
                )
                child_records[initiated.workflow_id] = record
                activities[initiated.workflow_id] = record
        elif event.HasField("start_child_workflow_execution_failed_event_attributes"):
            start_failed = event.start_child_workflow_execution_failed_event_attributes
            record = _for_initiated_event(start_failed.initiated_event_id)
            if record is not None:
                # WORKFLOW_ALREADY_EXISTS while waiting on the mutex; the
                # parent retries, so this is a wait state, not a failure.
                record.status = "waiting"
                record.last_attempt_failure = "another run of this child workflow is in progress"
        elif event.HasField("child_workflow_execution_started_event_attributes"):
            child_started = event.child_workflow_execution_started_event_attributes
            record = _for_initiated_event(child_started.initiated_event_id)
            if record is not None:
                record.status = "running"
                record.started_at = _event_time(event)
                if record.activity_id.startswith(_CONFIGURED_WORKFLOW_MUTEX_ID_PREFIX):
                    mutex_execution = (
                        child_started.workflow_execution.workflow_id,
                        child_started.workflow_execution.run_id,
                    )
        elif event.HasField("child_workflow_execution_completed_event_attributes"):
            child_completed = event.child_workflow_execution_completed_event_attributes
            record = _for_initiated_event(child_completed.initiated_event_id)
            if record is not None:
                result_value = _decode_result(
                    child_completed.result.payloads if child_completed.HasField("result") else []
                )
                domain_failure = _domain_failure(result_value)
                record.status = "failed" if domain_failure else "completed"
                record.closed_at = _event_time(event)
                if domain_failure:
                    record.failure = domain_failure
                if include_payload_previews:
                    record.result_preview = _render_preview(result_value)
        elif event.HasField("child_workflow_execution_failed_event_attributes"):
            child_failed = event.child_workflow_execution_failed_event_attributes
            record = _for_initiated_event(child_failed.initiated_event_id)
            if record is not None:
                record.status = "failed"
                record.closed_at = _event_time(event)
                record.failure = _failure_summary(child_failed.failure if child_failed.HasField("failure") else None)
        elif event.HasField("child_workflow_execution_timed_out_event_attributes"):
            child_timed_out = event.child_workflow_execution_timed_out_event_attributes
            record = _for_initiated_event(child_timed_out.initiated_event_id)
            if record is not None:
                record.status = "timed_out"
                record.closed_at = _event_time(event)
        elif event.HasField("child_workflow_execution_canceled_event_attributes"):
            child_canceled = event.child_workflow_execution_canceled_event_attributes
            record = _for_initiated_event(child_canceled.initiated_event_id)
            if record is not None:
                record.status = "canceled"
                record.closed_at = _event_time(event)
        elif event.HasField("child_workflow_execution_terminated_event_attributes"):
            child_terminated = event.child_workflow_execution_terminated_event_attributes
            record = _for_initiated_event(child_terminated.initiated_event_id)
            if record is not None:
                record.status = "terminated"
                record.closed_at = _event_time(event)
        elif event.HasField("workflow_execution_failed_event_attributes"):
            failed_attrs = event.workflow_execution_failed_event_attributes
            workflow_failure = _failure_summary(failed_attrs.failure if failed_attrs.HasField("failure") else None)
            if failed_attrs.failure.HasField("activity_failure_info"):
                failed_by = activities.get(failed_attrs.failure.activity_failure_info.activity_id)
            elif failed_attrs.failure.HasField("child_workflow_execution_failure_info"):
                child = failed_attrs.failure.child_workflow_execution_failure_info
                failed_by = child_records.get(child.workflow_execution.workflow_id)
        elif event.HasField("workflow_execution_terminated_event_attributes"):
            workflow_failure = event.workflow_execution_terminated_event_attributes.reason or "terminated"

    # The mutex child owns the real configured activities. Fold its history
    # into the parent detail so serialization does not hide the stage-level
    # activity information that the API exposed before the mutex wrapper.
    if mutex_execution is not None:
        client = await _get_client()
        mutex_handle = client.get_workflow_handle(mutex_execution[0], run_id=mutex_execution[1])
        nested = await _collect_activities(
            mutex_handle,
            include_payload_previews=include_payload_previews,
        )
        is_step = ":stage:" in mutex_execution[0]
        for key, activity in nested.activities.items():
            merged_key = key if key not in activities else f"{mutex_execution[0]}:{key}"
            activities[merged_key] = activity
            if is_step or key in nested.inside_steps:
                inside_steps.add(merged_key)
        if not is_step:
            workflow_failure = workflow_failure or nested.failure
            # A run that failed because its stages did failed by one of them.
            if failed_by is not None and failed_by is child_records.get(mutex_execution[0]):
                failed_by = nested.failed_by
        result_errors.update(nested.result_errors)

    return _RunHistory(activities, workflow_failure, failed_by, result_errors, inside_steps)


def _retry_state_label(retry_state: "temporalio.api.enums.v1.RetryState.ValueType") -> str | None:
    import temporalio.api.enums.v1

    if not retry_state:
        return None
    return _enum_label(temporalio.api.enums.v1.RetryState.Name(retry_state))


def _merge_pending_activities(activities: dict[str, WorkflowRunActivity], pending: Iterable[Any]) -> None:
    """Overlay live attempt/failure state for activities still in flight.

    History only shows an ActivityTaskStarted event once an attempt settles,
    so for running activities the describe() pending info is the source of
    truth for attempts and the latest failure.
    """
    import temporalio.api.enums.v1

    for info in pending:
        activity = activities.get(info.activity_id)
        if activity is None:
            continue
        state = temporalio.api.enums.v1.PendingActivityState.Name(info.state)
        activity.status = {
            "scheduled": "scheduled",
            "started": "running",
            "cancel_requested": "cancel_requested",
            "paused": "paused",
            "pause_requested": "paused",
        }.get(_enum_label(state), "running")
        activity.attempts = max(activity.attempts, info.attempt)
        if info.maximum_attempts:
            activity.maximum_attempts = info.maximum_attempts
        if info.HasField("last_started_time"):
            activity.started_at = info.last_started_time.ToDatetime(tzinfo=UTC).isoformat()
        if info.HasField("last_failure"):
            activity.last_attempt_failure = _failure_summary(info.last_failure)
