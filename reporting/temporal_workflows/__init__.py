"""Registry of code-defined Temporal workflows exposed as top-level activity types.

Each registered workflow is its own activity type in the configurable
workflow editor; ``ConfiguredWorkflow`` dispatches it as an awaited child
workflow. Workflow AI sessions run headlessly as the workflow's creator. When
the creator holds ``chat:bypass_permissions``, the session runs with action
confirmations bypassed (audit-logged in mcp_runtime); otherwise confirmation-
gated tools fail closed for the run.

This module is imported by the web process for the activity config schema, so
it must stay free of ``temporalio`` (and other heavy) imports.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from typing import TYPE_CHECKING, Any

from reporting.temporal_workflows.shared import (
    STATUS_COMPLETED_WITH_ERRORS,
    AgentChatResult,
    CveDependencyRemediationInput,
    CveDependencyRemediationResult,
    CveRepoReportInput,
    CveRepoReportResult,
)

if TYPE_CHECKING:
    from reporting.schema.report_config import ActionConfigFieldDef


@dataclass(frozen=True)
class WorkflowInputContext:
    """Common values available when constructing a workflow input."""

    scheduled_query_id: str
    creator_user_id: str
    rows: list[dict[str, Any]]
    chat_timeout_seconds: int
    # The activity's full parameters, so workflows with their own
    # config_fields can read per-workflow settings in their input factory.
    action_config: dict[str, Any] = field(default_factory=dict)


def _cve_repo_report_input(context: WorkflowInputContext) -> CveRepoReportInput:
    return CveRepoReportInput(
        scheduled_query_id=context.scheduled_query_id,
        creator_user_id=context.creator_user_id,
        rows=context.rows,
        chat_timeout_seconds=context.chat_timeout_seconds,
    )


def _cve_dependency_remediation_input(context: WorkflowInputContext) -> CveDependencyRemediationInput:
    # Remediation runs a full clone → upgrade → test → PR cycle, so it gets its
    # own (much larger) timeout instead of the context's generic chat activity
    # timeout. Lazy import keeps this module light for the web process.
    from reporting import settings
    from reporting.temporal_workflows import remediation_config

    if error := remediation_config.config_error(context.action_config):
        raise ValueError(error)
    return CveDependencyRemediationInput(
        scheduled_query_id=context.scheduled_query_id,
        creator_user_id=context.creator_user_id,
        rows=context.rows,
        timeout_seconds=settings.REMEDIATION_TIMEOUT_SECONDS,
        ci_watch_max_seconds=settings.REMEDIATION_CI_MAX_WAIT_SECONDS,
        ci_poll_seconds=settings.REMEDIATION_CI_POLL_SECONDS,
        ci_queued_stuck_seconds=settings.REMEDIATION_CI_QUEUED_STUCK_SECONDS,
        ci_fix_max_attempts=settings.REMEDIATION_CI_FIX_MAX_ATTEMPTS,
        open_vulnerabilities_cypher=remediation_config.open_vulnerabilities_cypher(context.action_config),
    )


class WorkflowConfigError(ValueError):
    """A stored activity's parameters cannot run. Its text is shown to users."""


@dataclass(frozen=True)
class WorkflowItemError:
    """One error in the result of a workflow that completed with errors."""

    message: str
    # What the error is about, such as an image or a repository.
    item: str | None = None
    # A short code for the cause, the same for every item it applies to. Errors with
    # the same reason are shown as one group.
    reason: str | None = None


@dataclass(frozen=True)
class WorkflowErrors:
    """The errors a workflow's output reports."""

    errors: Sequence[WorkflowItemError] = ()
    # How many there were, if the output does not have them all. The others are
    # counted as left out.
    total: int | None = None


@dataclass(frozen=True)
class WorkflowSpec:
    """A code-defined workflow exposed as a top-level workflow activity type."""

    name: str
    description: str
    # Raises WorkflowConfigError when the stored parameters can no longer run.
    input_factory: Callable[[WorkflowInputContext], object]
    # Whether the workflow needs a referenced-output row list. When False the
    # activity dispatches even without an input reference (e.g. a sync that runs
    # on a trigger alone).
    requires_rows: bool = True
    output_type: Any = dict[str, Any]
    # The activity type's ActionConfigFieldDef fields rendered in the workflow
    # editor (a callable so defaults can read settings lazily), and an
    # optional validator for the submitted activity parameters.
    config_fields: Callable[[], list["ActionConfigFieldDef"]] | None = None
    config_validator: Callable[[dict[str, Any]], str | None] | None = None
    # Config fields holding Cypher, validated read-only (validate_query) when
    # the workflow is saved; an empty value is not validated.
    cypher_config_fields: tuple[str, ...] = ()
    # Inspects the validated output_type instance for a partial failure the
    # workflow chose to report rather than raise (e.g. one failed dependency
    # remediation out of several). Returns STATUS_COMPLETED_WITH_ERRORS or
    # "completed". Workflows without one (the dict[str, Any] default output
    # type) are assumed always fully successful when they return at all.
    summarize_output: Callable[[Any], str] | None = None
    # Rewrites the parameters of an activity stored in a superseded shape. Given
    # a copy on every read of every stored activity of this type, so it must
    # return current parameters unchanged.
    migrate_parameters: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    # The errors in the validated output_type instance, for a run that completed with
    # errors. Called by the web service each time such a run is opened, also for output
    # of older versions, so it must only read what it is given. Without one, Seizu
    # lists the entries of the output that have an ``error`` or whose ``status`` is
    # ``failed``, with their ``reason`` and ``item``.
    #
    # Plugins may pass these fields by position: only ever add one at the end.
    item_errors: Callable[[Any], WorkflowErrors] | None = None

    def build_input(self, context: WorkflowInputContext) -> object:
        return self.input_factory(context)

    def summary_status(self, value: Any) -> str:
        return self.summarize_output(value) if self.summarize_output is not None else "completed"


def _cve_repo_report_errors(value: CveRepoReportResult) -> WorkflowErrors:
    errors = [
        WorkflowItemError(
            item=result.repo,
            message=result.error or f"The chat session ended as {result.status}",
            reason=None if result.status == "failed" else result.status,
        )
        for result in value.per_repo
        if result.status != "completed"
    ]
    return WorkflowErrors(errors)


def _cve_repo_report_summary(value: CveRepoReportResult) -> str:
    return STATUS_COMPLETED_WITH_ERRORS if _cve_repo_report_errors(value).errors else "completed"


# ci_status values meaning the PR is in a genuinely good end state ("" means
# CI watching was disabled or skipped, e.g. a run that only refreshed an
# already-open PR). Every other terminal ci_status (ci_failed, fix_failed,
# timed_out, error, no_checks, pr_closed, failures_commented) means the PR
# never reached passing CI, even though the remediation activity itself
# reported "completed" (it opened/updated the PR successfully).
_REMEDIATION_OK_CI_STATUSES = frozenset({"", "passed", "fixed", "merged"})


def _cve_dependency_remediation_errors(value: CveDependencyRemediationResult) -> WorkflowErrors:
    errors: list[WorkflowItemError] = []
    for result in value.per_dependency:
        item = f"{result.repo}: {result.package}"
        if result.status != "completed":
            message = result.error or result.output_tail or f"The remediation was {result.status}"
            if result.status == "skipped" and result.pr_url:
                message = f"Not run, because of {result.pr_url}"
            reason = None if result.status == "failed" else result.skip_reason or result.status
        elif result.ci_status not in _REMEDIATION_OK_CI_STATUSES:
            message = ": ".join(part for part in (result.pr_url, result.ci_detail or "CI did not pass") if part)
            reason = result.ci_status
        else:
            continue
        errors.append(WorkflowItemError(message=message, item=item, reason=reason))
    return WorkflowErrors(errors)


def _cve_dependency_remediation_summary(value: CveDependencyRemediationResult) -> str:
    return STATUS_COMPLETED_WITH_ERRORS if _cve_dependency_remediation_errors(value).errors else "completed"


def _agent_chat_input(context: WorkflowInputContext) -> object:
    from reporting.temporal_workflows import agent_chat_config

    return agent_chat_config.build_input(context)


def _remediation_config_fields() -> list["ActionConfigFieldDef"]:
    from reporting.temporal_workflows import remediation_config

    return remediation_config.config_fields()


def _remediation_config_validator(action_config: dict[str, Any]) -> str | None:
    from reporting.temporal_workflows import remediation_config

    return remediation_config.config_error(action_config)


def _agent_chat_config_fields() -> list["ActionConfigFieldDef"]:
    from reporting.temporal_workflows import agent_chat_config

    return agent_chat_config.config_fields()


def _agent_chat_config_validator(action_config: dict[str, Any]) -> str | None:
    from reporting.temporal_workflows import agent_chat_config

    return agent_chat_config.validate_config(action_config)


# A run that ends anything but cleanly (failed, blocked, out of budget) still
# returns a result, so surface it as a partial failure rather than success.
_AGENT_CHAT_OK_STATUSES = frozenset({"success", "partial"})


def _agent_chat_errors(value: AgentChatResult) -> WorkflowErrors:
    if value.status in _AGENT_CHAT_OK_STATUSES:
        return WorkflowErrors()
    error = WorkflowItemError(
        message=value.error or f"The chat session ended as {value.status}",
        reason=None if value.status == "failure" else value.status,
    )
    return WorkflowErrors([error])


def _agent_chat_summary(value: AgentChatResult) -> str:
    return STATUS_COMPLETED_WITH_ERRORS if _agent_chat_errors(value).errors else "completed"


BUILTIN_WORKFLOWS: dict[str, WorkflowSpec] = {
    "agent_chat": WorkflowSpec(
        name="agent_chat",
        description=(
            "Runs an AI chat session as the workflow's creator with a prompt you"
            " write. Optionally consumes an earlier stage's rows as untrusted"
            " evidence, and publishes the session's summary as its output for"
            " later stages to act on."
        ),
        input_factory=_agent_chat_input,
        # An input reference is optional: the prompt alone is a valid run.
        requires_rows=False,
        config_fields=_agent_chat_config_fields,
        config_validator=_agent_chat_config_validator,
        output_type=AgentChatResult,
        summarize_output=_agent_chat_summary,
        item_errors=_agent_chat_errors,
    ),
    "cve_repo_report": WorkflowSpec(
        name="cve_repo_report",
        description=(
            "Per affected repository, runs an AI chat session as the scheduled"
            " query's creator that evaluates newly discovered CVEs and"
            " creates/updates a versioned 'CVE Findings' report."
        ),
        input_factory=_cve_repo_report_input,
        output_type=CveRepoReportResult,
        summarize_output=_cve_repo_report_summary,
        item_errors=_cve_repo_report_errors,
    ),
    "cve_dependency_remediation": WorkflowSpec(
        name="cve_dependency_remediation",
        description=(
            "Per (repository, vulnerable dependency), remediates newly"
            " discovered CVEs: a coding-agent CLI in an isolated sandbox"
            " updates the dependency (with any code changes needed for"
            " compatibility) and opens a pull request (CI runs the tests, not"
            " the agent). Credentials are phase-isolated — the coding agent never"
            " sees the GitHub token. Runs only when configured"
            " (REMEDIATION_GITHUB_TOKEN plus an agent API key)."
        ),
        input_factory=_cve_dependency_remediation_input,
        config_fields=_remediation_config_fields,
        config_validator=_remediation_config_validator,
        cypher_config_fields=("open_vulnerabilities_cypher",),
        output_type=CveDependencyRemediationResult,
        summarize_output=_cve_dependency_remediation_summary,
        item_errors=_cve_dependency_remediation_errors,
    ),
}


@cache
def workflow_registry() -> Mapping[str, WorkflowSpec]:
    """Every registered workflow by name: Seizu's own and installed plugins'.

    Never call this while importing: plugins import this package, and Temporal's
    workflow sandbox imports it again for every workflow it loads.
    """
    from reporting.temporal_workflows.plugin_loader import plugin_workflow_specs

    return {**BUILTIN_WORKFLOWS, **plugin_workflow_specs()}


def get_workflow_spec(name: str) -> WorkflowSpec | None:
    return workflow_registry().get(name)


def enabled_workflow_names() -> list[str]:
    """Registered workflow names an operator has enabled for dispatch (sorted).

    ``TEMPORAL_ENABLED_WORKFLOWS`` empty → every registered workflow. Otherwise
    only the configured names that actually exist in the registry (unknown
    names are ignored). Lets an operator expose only a subset of workflows as
    activity types — e.g. enable ``cve_repo_report`` but not
    ``cve_dependency_remediation``. Lazy settings import keeps this module
    importable by the web process without heavy deps.
    """
    from reporting import settings

    configured = settings.TEMPORAL_ENABLED_WORKFLOWS
    if not configured:
        return sorted(workflow_registry())
    return sorted(name for name in configured if name in workflow_registry())


def get_enabled_workflow_spec(name: str) -> WorkflowSpec | None:
    """Return the spec only when it is both registered and operator-enabled."""
    if name not in enabled_workflow_names():
        return None
    return workflow_registry().get(name)
