"""Every error of one workflow run, grouped by cause, for the run detail API.

Errors come from two places: activities that failed outright, and activities that
returned normally and say in their result that part of the work failed. Results are
read when a run is opened, so nothing about errors is stored in workflow history.
"""

import logging
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import TypeAdapter

from reporting.schema.report_config import WorkflowRunActivity, WorkflowRunError, WorkflowRunErrorItem
from reporting.temporal_workflows import WorkflowItemError, get_workflow_spec
from reporting.temporal_workflows.shared import STATUS_COMPLETED_WITH_ERRORS

logger = logging.getLogger(__name__)

# What one run's response may hold. Errors past these are counted, not listed.
MAX_GROUPS = 100
MAX_ITEMS_PER_GROUP = 50
MAX_ITEMS = 500
_MESSAGE_HEAD_CHARS = 300
_MESSAGE_TAIL_CHARS = 700
_MAX_LABEL_CHARS = 300

# Also read by ``src/workflowRunStages.ts``.
_STAGED_ID_RE = re.compile(r"(?:^|:)stage:(\d+):activity:(\d+):([^:]+):([^:]+)$")
# Records of a step that run beside the workflow it is named for.
_HELPER_KINDS = frozenset(("build_input", "normalize_output"))
# The child that runs the stages. It fails with the error of one of them.
_EXECUTION_TYPE = "seizu_configured_workflow_execution"
_FAILED_STATUSES = {"failed": "Failed", "timed_out": "Timed out", "terminated": "Terminated"}
# How deep the generic reader looks for entries in a result.
_MAX_RESULT_DEPTH = 6
_NOT_A_NAME = frozenset(("status", "error", "reason", "output_tail"))


@dataclass(frozen=True)
class RunErrors:
    groups: list[WorkflowRunError]
    # Every error, listed or not.
    total: int
    # Of those, the ones left out because the list was too long.
    omitted: int
    # Of those, the ones in activity results the caller may not read.
    withheld: int


def is_partial_failure(result: Any) -> bool:
    """Whether a stage activity's result says that part of its work failed."""
    if not isinstance(result, dict):
        return False
    metadata = result.get("metadata")
    return isinstance(metadata, dict) and metadata.get("status") == STATUS_COMPLETED_WITH_ERRORS


def result_errors(result: Mapping[str, Any]) -> list[WorkflowItemError]:
    """The errors in the result of an activity that completed with errors. Never empty."""
    value = result.get("value")
    errors = _declared_errors(result["metadata"].get("workflow"), value)
    if errors is None:
        errors = list(_entry_errors(value))
    return errors or [WorkflowItemError(message="Completed with errors. The activity's result does not say which.")]


def _declared_errors(workflow_name: Any, value: Any) -> list[WorkflowItemError] | None:
    """What the workflow's own ``item_errors`` says, or None if it has none or it fails."""
    spec = get_workflow_spec(workflow_name) if isinstance(workflow_name, str) else None
    if spec is None or spec.item_errors is None:
        return None
    try:
        return list(spec.item_errors(TypeAdapter(spec.output_type).validate_python(value)))
    except Exception:
        # A result stored by another version of the workflow must not hide the run.
        logger.warning("Could not read the errors of a %s result", workflow_name, exc_info=True)
        return None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _entry_errors(value: Any, depth: int = 0) -> Iterator[WorkflowItemError]:
    """Entries anywhere in a result that have an ``error``, or whose ``status`` is ``failed``."""
    if depth > _MAX_RESULT_DEPTH:
        return
    if isinstance(value, list):
        for entry in value:
            yield from _entry_errors(entry, depth + 1)
    elif isinstance(value, dict):
        error, reason = _text(value.get("error")), _text(value.get("reason"))
        if error or value.get("status") == "failed":
            # An entry names what it is about first, as in ``{"image": …, "status": …}``.
            name = next((text for key, v in value.items() if key not in _NOT_A_NAME and (text := _text(v))), None)
            yield WorkflowItemError(
                message=error or _text(value.get("output_tail")) or "Failed",
                item=name if depth else None,
                reason=reason,
            )
            return
        for entry in value.values():
            if isinstance(entry, (list, dict)):
                yield from _entry_errors(entry, depth + 1)


def _shorten(text: str, head: int = _MESSAGE_HEAD_CHARS, tail: int = _MESSAGE_TAIL_CHARS) -> str:
    # Both ends: errors start with what failed, and command output ends with why.
    text = text.strip()
    return text if len(text) <= head + tail else f"{text[:head]} … {text[-tail:]}"


def _label(text: str | None) -> str | None:
    return _shorten(text, _MAX_LABEL_CHARS // 2, _MAX_LABEL_CHARS // 2) if text else None


@dataclass(frozen=True)
class _Step:
    """Where errors come from: a stage's activity, or one of the engine's own."""

    activity: str
    activity_id: str | None = None
    stage: int | None = None
    position: int | None = None
    output: str | None = None


def summarize_run_errors(
    activities: Sequence[WorkflowRunActivity],
    results: Mapping[str, list[WorkflowItemError]],
    *,
    run_status: str,
    run_failure: str | None,
    include_results: bool,
) -> RunErrors:
    """Group a run's errors by step and cause, in the order of its stages.

    ``results`` has the errors read from activity results, by activity id. Without
    ``include_results`` they are only counted, as results are for those who can edit
    the workflow. Attempts that were retried are not errors of the run.
    """
    found: list[tuple[_Step, list[WorkflowItemError]]] = []
    withheld = 0
    kinds: dict[tuple[int, int], str] = {}
    partial: set[tuple[int, int]] = set()
    for activity in activities:
        if match := _STAGED_ID_RE.search(activity.activity_id):
            key = (int(match[1]), int(match[2]))
            if match[4] not in _HELPER_KINDS or key not in kinds:
                kinds[key] = match[4]
            if activity.activity_id in results:
                partial.add(key)
    for activity in activities:
        match = _STAGED_ID_RE.search(activity.activity_id)
        if match is None:
            step = _Step(activity=activity.activity_type, activity_id=activity.activity_id)
        else:
            key = (int(match[1]), int(match[2]))
            step = _Step(kinds[key], activity.activity_id, key[0], key[1], match[3])
        if (errors := results.get(activity.activity_id)) is not None:
            if include_results:
                found.append((step, errors))
            else:
                withheld += len(errors)
        elif activity.status in _FAILED_STATUSES and activity.activity_type != _EXECUTION_TYPE:
            # The step's result already names what this would only sum up.
            if match is None or key not in partial:
                message = activity.failure or _FAILED_STATUSES[activity.status]
                found.append((step, [WorkflowItemError(message=message)]))
    # A failed run repeats the error of one activity. Any other end has its own cause.
    if run_status in _FAILED_STATUSES and (run_status != "failed" or not found):
        message = run_failure or f"The run {_FAILED_STATUSES[run_status].lower()}"
        found.append((_Step(activity="run"), [WorkflowItemError(message=message)]))

    # Stages first, in order; then the engine's own activities, which come around them.
    found.sort(key=lambda entry: (entry[0].stage is None, entry[0].stage or 0, entry[0].position or 0))
    groups = [group for step, errors in found for group in _group(step, errors)]
    total = withheld + sum(group.count for group in groups)
    groups = groups[:MAX_GROUPS]
    room = MAX_ITEMS
    for group in groups:
        group.items = group.items[: min(room, MAX_ITEMS_PER_GROUP)]
        room -= len(group.items)
    omitted = total - withheld - (MAX_ITEMS - room)
    return RunErrors(groups=groups, total=total, omitted=omitted, withheld=withheld)


def _group(step: _Step, errors: Iterable[WorkflowItemError]) -> list[WorkflowRunError]:
    """One group for each reason, or for each message without one; the largest first."""
    causes: dict[tuple[str | None, str], list[WorkflowItemError]] = {}
    for error in errors:
        causes.setdefault((error.reason, "" if error.reason else error.message), []).append(error)
    groups = []
    for (reason, _), members in causes.items():
        shared = members[0].message if len({member.message for member in members}) == 1 else None
        groups.append(
            WorkflowRunError(
                stage=step.stage,
                activity_position=step.position,
                activity_id=step.activity_id,
                activity=step.activity,
                output=step.output,
                reason=_label(reason),
                message=_shorten(shared) if shared else None,
                count=len(members),
                items=[
                    WorkflowRunErrorItem(
                        item=_label(member.item),
                        message=None if shared else _shorten(member.message),
                    )
                    for member in members[:MAX_ITEMS_PER_GROUP]
                ],
            )
        )
    return sorted(groups, key=lambda group: -group.count)
