"""What a configured workflow says about rows it dropped over its limits (WF-034)."""

from dataclasses import dataclass
from typing import Any

from temporalio import activity

from reporting.temporal_workflows.shared import STATUS_COMPLETED_WITH_ERRORS

# Parameter of an activity: rows over its row limit are not wanted, as in a "top 10".
# Nothing else says so. The limit itself can be a default that the editor saved.
DROP_EXTRA_ROWS = "drop_extra_rows"

# Key of an activity's metadata, read by ``workflow_run_errors``.
ROWS_DROPPED = "rows_dropped"


def without_row_options(parameters: dict[str, Any]) -> dict[str, Any]:
    """Parameters for an activity's own code, which does not declare this option."""
    return {key: value for key, value in parameters.items() if key != DROP_EXTRA_ROWS}


@dataclass(frozen=True)
class DroppedRows:
    # ``row_limit`` or ``byte_limit``.
    limit: str
    maximum: int
    # None if there were more, but not how many.
    dropped: int | None
    # Over the row limit of an activity that says so: reported, but not an error.
    intended: bool

    def metadata(self, what: str) -> dict[str, Any]:
        if self.limit == "row_limit":
            limit = f"its limit of {self.maximum} {'row' if self.maximum == 1 else 'rows'}"
        else:
            limit = f"WORKFLOW_RESULT_MAX_BYTES ({self.maximum} bytes)"
        count = "More rows" if self.dropped is None else f"{self.dropped} {'row' if self.dropped == 1 else 'rows'}"
        verb = "was" if self.dropped == 1 else "were"
        return {
            "limit": self.limit,
            "maximum": self.maximum,
            "dropped": self.dropped,
            "intended": self.intended,
            "message": f"{count} of {what} {verb} dropped: over {limit}",
        }


def dropped_rows(
    bounds: dict[str, Any],
    *,
    max_rows: int | None,
    max_bytes: int,
    intended: bool,
    more_rows: bool = False,
) -> list[DroppedRows]:
    """What ``bounded_json_rows`` dropped, by limit.

    ``more_rows`` says that the source stopped at ``max_rows`` and had more.
    """
    found = []
    kept = original = int(bounds["original_row_count"])
    if max_rows is not None and "row_limit" in bounds["truncated_reasons"]:
        kept = max_rows
    if max_rows is not None and (more_rows or kept < original):
        found.append(DroppedRows("row_limit", max_rows, None if more_rows else original - kept, intended))
    # An empty list can be over the byte limit too, with nothing to drop.
    if "byte_limit" in bounds["truncated_reasons"] and kept > int(bounds["row_count"]):
        found.append(DroppedRows("byte_limit", max_bytes, kept - int(bounds["row_count"]), False))
    return found


def report_dropped(found: list[DroppedRows], *, what: str, name: str) -> dict[str, Any]:
    """Log dropped rows, and return the activity metadata that reports them. Empty if none."""
    if not found:
        return {}
    entries = [entry.metadata(what) for entry in found]
    for entry in entries:
        log = activity.logger.info if entry["intended"] else activity.logger.warning
        log("Workflow activity '%s': %s", name, entry["message"])
    metadata: dict[str, Any] = {ROWS_DROPPED: entries}
    if not all(entry.intended for entry in found):
        metadata["status"] = STATUS_COMPLETED_WITH_ERRORS
    return metadata
