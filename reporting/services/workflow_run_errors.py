"""Every error of one workflow run, grouped by cause, for the run detail API.

Errors come from two places: activities that failed outright, and activities that
returned normally and say in their result that part of the work failed. Results are
read when a run is opened, so nothing about errors is stored in workflow history.
"""

import heapq
import logging
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import TypeAdapter

from reporting.schema.report_config import WorkflowRunActivity, WorkflowRunError, WorkflowRunErrorItem
from reporting.temporal_workflows import WorkflowErrors, WorkflowItemError, get_workflow_spec
from reporting.temporal_workflows.row_limits import ROWS_DROPPED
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
    # Of those, the ones left out because a list was too long, here or in a result.
    omitted: int
    # Of those, the ones in activity results the caller may not read.
    withheld: int


def is_partial_failure(result: Any) -> bool:
    """Whether a stage activity's result says that part of its work failed."""
    if not isinstance(result, dict):
        return False
    metadata = result.get("metadata")
    return isinstance(metadata, dict) and metadata.get("status") == STATUS_COMPLETED_WITH_ERRORS


def result_errors(result: Mapping[str, Any]) -> WorkflowErrors:
    """The errors in the result of an activity that completed with errors. Never none."""
    metadata = result["metadata"]
    if ROWS_DROPPED in metadata:
        # Its value is not read: rows of the graph can have an ``error`` of their own.
        return WorkflowErrors(_dropped_rows_errors(metadata[ROWS_DROPPED]))
    value = result.get("value")
    workflow_name = metadata.get("workflow")
    found = _declared_errors(workflow_name, value)
    if found is None and workflow_name == "trivy_image_scan":
        found = _trivy_errors(value)
    if found is None:
        found = WorkflowErrors(list(_entry_errors(value)))
    if found.errors or found.total:
        return found
    return WorkflowErrors([WorkflowItemError("Completed with errors. The activity's result does not say which.")])


def _dropped_rows_errors(entries: Iterable[Mapping[str, Any]]) -> list[WorkflowItemError]:
    return [
        WorkflowItemError(message=entry["message"], reason=entry["limit"]) for entry in entries if not entry["intended"]
    ]


def _declared_errors(workflow_name: Any, value: Any) -> WorkflowErrors | None:
    """What the workflow's own ``item_errors`` says, or None if it has none or it fails."""
    spec = get_workflow_spec(workflow_name) if isinstance(workflow_name, str) else None
    if spec is None or spec.item_errors is None:
        return None
    try:
        return spec.item_errors(TypeAdapter(spec.output_type).validate_python(value))
    except Exception as exc:
        # A result stored by another version of the workflow must not hide the run. Only
        # the type is logged: the text can quote the result, which not everyone may read.
        logger.warning("Could not read the errors of a %s result: %s", workflow_name, type(exc).__name__)
        return None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _trivy_errors(value: Any) -> WorkflowErrors | None:
    """Errors of a Trivy scan, for versions of its plugin that do not declare them.

    The result lists only the images that fit, and counts them all.
    """
    if not isinstance(value, dict) or not isinstance(value.get("images"), list):
        return None
    errors = []
    for image in value["images"]:
        if not isinstance(image, dict) or image.get("status") not in ("failed", "refused"):
            continue
        name, platform = _text(image.get("image")), _text(image.get("platform"))
        errors.append(
            WorkflowItemError(
                message=_text(image.get("error")) or "Failed",
                item=f"{name} ({platform})" if name and platform else name,
                reason=_text(image.get("reason")),
            )
        )
    counts = [value.get("images_failed"), value.get("images_refused")]
    return WorkflowErrors(errors, total=sum(count for count in counts if isinstance(count, int)))


def _entry_errors(value: Any, depth: int = 0) -> Iterator[WorkflowItemError]:
    """Entries anywhere in a result that have an ``error``, or whose ``status`` is ``failed``."""
    if depth > _MAX_RESULT_DEPTH:
        return
    if isinstance(value, list):
        for entry in value:
            yield from _entry_errors(entry, depth + 1)
    elif isinstance(value, dict):
        error = _text(value.get("error"))
        if error or value.get("status") == "failed":
            yield WorkflowItemError(
                message=error or _text(value.get("output_tail")) or "Failed",
                item=_entry_name(value) if depth else None,
                reason=_text(value.get("reason")),
            )
            return
        for entry in value.values():
            if isinstance(entry, (list, dict)):
                yield from _entry_errors(entry, depth + 1)


def _entry_name(entry: Mapping[str, Any]) -> str | None:
    """What an entry is about: its ``item``, or its only other text.

    Never the first of several: Temporal stores a result with its keys sorted.
    """
    if item := _text(entry.get("item")):
        return item
    texts = [text for key, value in entry.items() if key not in _NOT_A_NAME and (text := _text(value))]
    return texts[0] if len(texts) == 1 else None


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


@dataclass
class _Cause:
    """Errors of one step with the same cause. Holds no more of them than can be listed."""

    step: _Step
    reason: str | None
    # An activity, or the run, that failed outright: listed before errors in results.
    outright: bool
    count: int = 0
    members: list[WorkflowItemError] = field(default_factory=list)
    same_message: bool = True

    def add(self, error: WorkflowItemError) -> None:
        self.count += 1
        if len(self.members) < MAX_ITEMS_PER_GROUP:
            self.members.append(error)
        self.same_message = self.same_message and error.message == self.members[0].message

    def build(self, room: int) -> WorkflowRunError:
        first = self.members[0].message
        return WorkflowRunError(
            stage=self.step.stage,
            activity_position=self.step.position,
            activity_id=self.step.activity_id,
            activity=self.step.activity,
            output=self.step.output,
            reason=_label(self.reason),
            message=_shorten(first) if self.same_message else None,
            count=self.count,
            items=[
                WorkflowRunErrorItem(
                    item=_label(member.item), message=None if self.same_message else _shorten(member.message)
                )
                for member in self.members[:room]
            ],
        )


def _causes(step: _Step, errors: Iterable[WorkflowItemError], *, outright: bool = False) -> list[_Cause]:
    """One for each reason, or for each message without one."""
    causes: dict[tuple[str | None, str], _Cause] = {}
    for error in errors:
        key = (error.reason, "" if error.reason else error.message)
        if (cause := causes.get(key)) is None:
            cause = causes[key] = _Cause(step, error.reason, outright)
        cause.add(error)
    return list(causes.values())


def summarize_run_errors(
    activities: Sequence[WorkflowRunActivity],
    results: Mapping[str, WorkflowErrors],
    *,
    run_status: str,
    run_failure: str | None,
    failed_by: WorkflowRunActivity | None = None,
    include_results: bool,
) -> RunErrors:
    """Group a run's errors by step and cause, in the order of its stages.

    ``results`` has the errors read from activity results, by activity id. Without
    ``include_results`` they are only counted, as results are for those who can edit
    the workflow. Attempts that were retried are not errors of the run. ``failed_by`` is
    the one of ``activities`` whose failure Temporal says ended the run.
    """
    causes: list[_Cause] = []
    total = withheld = 0
    explained = False
    kinds: dict[tuple[int, int], str] = {}
    partial: set[tuple[int, int]] = set()
    for activity in activities:
        if match := _STAGED_ID_RE.search(activity.activity_id):
            key = (int(match[1]), int(match[2]))
            if match[4] not in _HELPER_KINDS or key not in kinds:
                kinds[key] = match[4]
            # Rows dropped from a step's input do not explain a failure of the step.
            if activity.activity_id in results and match[4] != "build_input":
                partial.add(key)
    for activity in activities:
        match = _STAGED_ID_RE.search(activity.activity_id)
        if match is None:
            step = _Step(activity=activity.activity_type, activity_id=activity.activity_id)
        else:
            key = (int(match[1]), int(match[2]))
            step = _Step(kinds[key], activity.activity_id, key[0], key[1], match[3])
        if (found := results.get(activity.activity_id)) is not None:
            count = max(len(found.errors), found.total or 0)
            total += count
            if include_results:
                causes += _causes(step, found.errors)
            else:
                withheld += count
        elif activity.status in _FAILED_STATUSES and activity.activity_type != _EXECUTION_TYPE:
            # The step's result already names what this would only sum up.
            if match is None or key not in partial:
                message = activity.failure or _FAILED_STATUSES[activity.status]
                causes += _causes(step, [WorkflowItemError(message)], outright=True)
                total += 1
                explained = explained or activity is failed_by
    # A failed run repeats the failure of the activity that ended it, if one did.
    if run_status in _FAILED_STATUSES and not (run_status == "failed" and explained):
        message = run_failure or f"The run {_FAILED_STATUSES[run_status].lower()}"
        causes += _causes(_Step(activity="run"), [WorkflowItemError(message)], outright=True)
        total += 1

    # What does not fit is never built: a result can have thousands of causes.
    listed = heapq.nlargest(MAX_GROUPS, causes, key=_priority)
    listed.sort(key=lambda cause: _place(cause.step))
    room = MAX_ITEMS
    groups: list[WorkflowRunError] = []
    for cause in listed:
        # Every group after this one still gets an item.
        spare = room - (len(listed) - len(groups) - 1)
        group = cause.build(min(spare, MAX_ITEMS_PER_GROUP))
        room -= len(group.items)
        groups.append(group)
    return RunErrors(groups=groups, total=total, omitted=total - withheld - (MAX_ITEMS - room), withheld=withheld)


def _priority(cause: _Cause) -> tuple[bool, bool, int]:
    """What to list when not all fits: what ended the run, what failed outright, then the largest."""
    return (_place(cause.step)[0] == 0, cause.outright, cause.count)


def _place(step: _Step) -> tuple[int, int, int]:
    """The run itself, then its stages in order, then the engine's activities around them."""
    if step.stage is None:
        return (0 if step.activity_id is None else 2, 0, 0)
    return (1, step.stage, step.position or 0)
