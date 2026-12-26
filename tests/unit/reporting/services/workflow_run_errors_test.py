import json

from temporalio.converter import DataConverter

from reporting import workflow_plugins
from reporting.schema.report_config import WorkflowRunActivity
from reporting.services import workflow_run_errors
from reporting.temporal_workflows import BUILTIN_WORKFLOWS, WorkflowErrors, WorkflowItemError, WorkflowSpec
from reporting.temporal_workflows.shared import (
    AgentChatResult,
    CveDependencyRemediationResult,
    CveRepoReportResult,
    DependencyRemediationResult,
    RepoChatResult,
)

_SCAN = "stage:2:activity:1:scan:normalize_output"


def _activity(activity_id, status="completed", activity_type="some_activity", failure=None, **kwargs):
    return WorkflowRunActivity(
        activity_id=activity_id, activity_type=activity_type, status=status, failure=failure, **kwargs
    )


def _summarize(
    activities, results=None, *, status="completed_with_errors", failure=None, failed_by=None, include_results=True
):
    wrapped = {
        key: WorkflowErrors(found) if isinstance(found, list) else found for key, found in (results or {}).items()
    }
    return workflow_run_errors.summarize_run_errors(
        activities,
        wrapped,
        run_status=status,
        run_failure=failure,
        failed_by=failed_by,
        include_results=include_results,
    )


def _result(value, workflow="not_installed"):
    return {"output_id": "x", "value": value, "metadata": {"status": "completed_with_errors", "workflow": workflow}}


def _errors(result):
    return list(workflow_run_errors.result_errors(result).errors)


def _spec(mocker, **kwargs):
    spec = WorkflowSpec(name="example", description="", input_factory=lambda context: {}, **kwargs)
    mocker.patch.object(workflow_run_errors, "get_workflow_spec", return_value=spec)


def test_partial_failure_is_read_from_activity_metadata_only():
    assert workflow_run_errors.is_partial_failure(_result({}))
    assert not workflow_run_errors.is_partial_failure({"status": "completed_with_errors"})
    assert not workflow_run_errors.is_partial_failure({"metadata": {"status": "completed"}})
    assert not workflow_run_errors.is_partial_failure({"metadata": None})
    assert not workflow_run_errors.is_partial_failure([])


def test_entries_with_errors_are_found_without_a_declared_reader():
    scan = {
        "images": [
            {"item": "quay.io/a", "status": "refused", "reason": "registry_not_allowed", "error": "no"},
            {"image": "docker.io/b", "status": "failed", "error": ""},
            {"image": "docker.io/c", "status": "completed", "error": ""},
        ]
    }
    assert _errors(_result(scan)) == [
        WorkflowItemError(message="no", item="quay.io/a", reason="registry_not_allowed"),
        WorkflowItemError(message="Failed", item="docker.io/b"),
    ]
    sync = {
        "status": "completed_with_errors",
        "stages": [
            {
                "results": [
                    {"module": "aws", "status": "failed", "output_tail": "denied"},
                    {"module": "gcp", "status": "skipped", "output_tail": "skipped: earlier stage failed"},
                ]
            }
        ],
    }
    assert _errors(_result(sync)) == [WorkflowItemError(message="denied", item="aws")]
    assert _errors(_result({"thread_id": "t", "error": "boom"})) == [WorkflowItemError(message="boom")]


def test_a_result_that_names_no_error_still_has_one():
    [error] = _errors(_result({"count": 3}))
    assert "does not say which" in error.message


def test_a_declared_reader_is_used_and_may_fail(mocker):
    value = {"entries": [{"name": "a", "error": "generic"}]}
    declared = workflow_plugins.WorkflowItemError(message="declared", item="a")
    _spec(mocker, item_errors=lambda output: workflow_plugins.WorkflowErrors([declared]))
    assert _errors(_result(value)) == [declared]

    def broken(output):
        raise KeyError("missing")

    _spec(mocker, item_errors=broken)
    assert _errors(_result(value)) == [WorkflowItemError(message="generic", item="a")]


def test_errors_are_grouped_by_reason_then_message():
    errors = [
        WorkflowItemError(message="bad name", item="z"),
        WorkflowItemError(message="a is not allowed", item="a", reason="registry_not_allowed"),
        WorkflowItemError(message="b is not allowed", item="b", reason="registry_not_allowed"),
        WorkflowItemError(message="slow", item="c", reason="timed_out"),
        WorkflowItemError(message="slow", item="d", reason="timed_out"),
        WorkflowItemError(message="slow", item="e", reason="timed_out"),
    ]
    summary = _summarize(
        [
            _activity("stage:2:activity:1:scan:build_input"),
            _activity("mutex:1:stage:2:activity:1:scan:trivy_image_scan"),
            _activity(_SCAN, "completed_with_errors"),
        ],
        {_SCAN: errors},
    )

    assert (summary.total, summary.omitted, summary.withheld) == (6, 0, 0)
    timed_out, refused, other = summary.groups
    assert (timed_out.stage, timed_out.activity_position, timed_out.output) == (2, 1, "scan")
    # Named for the workflow, not for the helper whose result was read.
    assert timed_out.activity == "trivy_image_scan"
    assert (timed_out.reason, timed_out.message, timed_out.count) == ("timed_out", "slow", 3)
    assert [(entry.item, entry.message) for entry in timed_out.items] == [("c", None), ("d", None), ("e", None)]
    # The messages differ, so each error keeps its own.
    assert (refused.reason, refused.message) == ("registry_not_allowed", None)
    assert [entry.message for entry in refused.items] == ["a is not allowed", "b is not allowed"]
    assert (other.reason, other.message) == (None, "bad name")


def test_every_failed_activity_is_listed_in_stage_order():
    ended = _activity("stage:2:activity:1:a:query", "failed", failure="ValueError: one")
    summary = _summarize(
        [
            _activity(
                "mutex", "failed", "seizu_configured_workflow_execution", "ActivityError: x; caused by: ValueError: one"
            ),
            _activity("7", "failed", "record_configured_workflow_result", "database is down"),
            _activity("stage:2:activity:2:b:query", "timed_out"),
            ended,
            _activity("stage:1:activity:1:rows:query", last_attempt_failure="retried", attempts=2),
        ],
        status="failed",
        failure="ChildWorkflowError: x; caused by: ValueError: one",
        failed_by=ended,
    )
    assert [(group.stage, group.activity_position, group.message) for group in summary.groups] == [
        (2, 1, "ValueError: one"),
        (2, 2, "Timed out"),
        (None, None, "database is down"),
    ]
    assert summary.groups[2].activity == "record_configured_workflow_result"


def test_a_runs_own_failure_is_listed_when_no_activity_explains_it():
    [group] = _summarize([], status="failed", failure="boom").groups
    assert (group.activity, group.activity_id, group.message) == ("run", None, "boom")
    [group] = _summarize([], status="timed_out").groups
    assert group.message == "The run timed out"
    # Ending a run is a cause of its own, whatever failed before it.
    failed = _activity("stage:1:activity:1:a:query", "failed", failure="x")
    summary = _summarize([failed], status="terminated", failure="stopped by ops")
    assert [group.message for group in summary.groups] == ["stopped by ops", "x"]


def test_a_child_that_reports_its_own_failure_is_not_listed_twice():
    summary = _summarize(
        [
            _activity("m:stage:2:activity:1:scan:example", "failed", failure="failed"),
            _activity(_SCAN, "completed_with_errors"),
        ],
        {_SCAN: [WorkflowItemError(message="denied", item="aws")]},
    )
    assert [group.message for group in summary.groups] == ["denied"]


def test_a_reader_learns_how_many_result_errors_there_are_but_not_what_they_say():
    summary = _summarize(
        [
            _activity("stage:1:activity:1:a:query", "failed", failure="ValueError: one"),
            _activity(_SCAN, "completed_with_errors"),
        ],
        {_SCAN: [WorkflowItemError(message="internal.example", item="registry.internal.example/app")] * 3},
        include_results=False,
    )
    assert (summary.total, summary.omitted, summary.withheld) == (4, 0, 3)
    assert [group.message for group in summary.groups] == ["ValueError: one"]


def test_a_long_list_is_cut_and_says_by_how_much():
    many = [WorkflowItemError(message="same", item=str(n)) for n in range(120)]
    distinct = [WorkflowItemError(message=f"error {n} {'x' * 5000}", item="i") for n in range(200)]
    summary = _summarize([_activity(_SCAN, "completed_with_errors")], {_SCAN: many + distinct})

    assert summary.total == 320
    assert len(summary.groups) == workflow_run_errors.MAX_GROUPS
    assert all(group.items for group in summary.groups)
    assert (summary.groups[0].count, len(summary.groups[0].items)) == (120, workflow_run_errors.MAX_ITEMS_PER_GROUP)
    listed = sum(len(group.items) for group in summary.groups)
    assert summary.omitted == 320 - listed
    assert all(len(group.message or "") < 1100 for group in summary.groups)


def test_the_built_in_workflows_name_their_errors():
    def errors(name, value):
        spec = BUILTIN_WORKFLOWS[name]
        found = spec.item_errors(value).errors
        # The status and the list must never disagree.
        assert spec.summary_status(value) == ("completed_with_errors" if found else "completed")
        return [(error.item, error.reason, error.message) for error in found]

    assert errors("agent_chat", AgentChatResult()) == []
    assert errors("agent_chat", AgentChatResult(status="blocked")) == [
        (None, "blocked", "The chat session ended as blocked")
    ]
    assert errors(
        "cve_repo_report",
        CveRepoReportResult(
            per_repo=[
                RepoChatResult(repo="o/ok", thread_id=None, summary=""),
                RepoChatResult(repo="o/bad", thread_id=None, summary="", error="boom", status="failed"),
            ]
        ),
    ) == [("o/bad", None, "boom")]
    pr = "https://github.com/o/r/pull/1"
    assert errors(
        "cve_dependency_remediation",
        CveDependencyRemediationResult(
            per_dependency=[
                DependencyRemediationResult(repo="o/r", package="ok", ci_status="passed"),
                DependencyRemediationResult(repo="o/r", package="a", status="failed", error="no fork"),
                DependencyRemediationResult(
                    repo="o/r", package="b", status="skipped", skip_reason="open_pr", pr_url=pr
                ),
                DependencyRemediationResult(
                    repo="o/r", package="c", ci_status="ci_failed", ci_detail="failing checks: test", pr_url=pr
                ),
            ]
        ),
    ) == [
        ("o/r: a", None, "no fork"),
        ("o/r: b", "open_pr", f"Not run, because of {pr}"),
        ("o/r: c", "ci_failed", f"{pr}: failing checks: test"),
    ]


def _stored(value):
    """A value as Temporal gives it back, with its keys sorted."""
    converter = DataConverter.default.payload_converter
    return converter.from_payloads(converter.to_payloads([value]))[0]


def test_a_trivy_scan_names_the_image_and_counts_those_its_result_left_out():
    scan = {
        "images": [
            {
                "image": "docker.io/b:1",
                "platform": "linux/amd64",
                "status": "failed",
                "digest": "sha256:1",
                "error": "no",
                "reason": "timed_out",
            },
            {"image": "docker.io/c", "status": "completed", "digest": "sha256:2", "error": ""},
        ],
        "images_failed": 2,
        "images_refused": 1,
    }
    errors = workflow_run_errors.result_errors(_stored(_result(scan, "trivy_image_scan")))
    assert errors == WorkflowErrors(
        [WorkflowItemError(message="no", item="docker.io/b:1 (linux/amd64)", reason="timed_out")], total=3
    )

    summary = _summarize([_activity(_SCAN, "completed_with_errors")], {_SCAN: errors})
    assert (summary.total, summary.omitted, len(summary.groups)) == (3, 2, 1)
    hidden = _summarize([_activity(_SCAN, "completed_with_errors")], {_SCAN: errors}, include_results=False)
    assert (hidden.total, hidden.omitted, hidden.withheld) == (3, 0, 3)


def test_an_entry_with_several_texts_is_not_named_by_a_guess():
    entry = {"url": "https://x", "digest": "sha256:1", "error": "boom"}
    assert _errors(_stored(_result({"entries": [entry]}))) == [WorkflowItemError(message="boom")]


def test_a_failing_reader_logs_nothing_of_the_result(mocker, caplog):
    def broken(output):
        raise ValueError(json.dumps(output))

    value = {"entries": [{"item": "internal.example", "error": "secret text"}]}
    _spec(mocker, item_errors=broken)
    workflow_run_errors.result_errors(_result(value, "example"))
    _spec(mocker, output_type=dict[str, int], item_errors=lambda output: WorkflowErrors())
    workflow_run_errors.result_errors(_result(value, "example"))

    assert "ValueError" in caplog.text and "ValidationError" in caplog.text
    assert "secret text" not in caplog.text and "internal.example" not in caplog.text


def test_the_failure_that_ended_a_run_is_listed_beside_errors_that_did_not():
    run_failure = "Child Workflow execution failed; caused by: ValueError: the end"
    activities = [
        _activity("m:stage:1:activity:1:own:example", "failed", failure="failed"),
        _activity("stage:2:activity:1:scan:normalize_output", "completed_with_errors"),
    ]
    summary = _summarize(
        activities, {_SCAN: [WorkflowItemError(message="earlier")]}, status="failed", failure=run_failure
    )
    assert [(group.activity, group.message) for group in summary.groups] == [
        ("run", run_failure),
        ("example", "failed"),
        ("normalize_output", "earlier"),
    ]
    # The same words are no proof: only Temporal says which failure ended the run.
    same = _activity("a", "failed", failure="TimeoutError: a; caused by: ValueError: the end")
    assert _summarize([same], status="failed", failure=run_failure).total == 2
    assert _summarize([same], status="failed", failure=run_failure, failed_by=same).total == 1


def test_what_ended_the_run_is_listed_however_many_activities_failed():
    activities = [
        _activity(f"stage:1:activity:{n}:out:query", "failed", failure=f"error {n}")
        for n in range(1, workflow_run_errors.MAX_GROUPS + 1)
    ]
    summary = _summarize(activities, status="failed", failure="the end")
    assert summary.groups[0].message == "the end"
    assert (len(summary.groups), summary.omitted) == (workflow_run_errors.MAX_GROUPS, 1)


def test_outright_failures_are_never_cut_for_errors_in_results(mocker):
    built = mocker.spy(workflow_run_errors, "WorkflowRunError")
    distinct = [WorkflowItemError(message=f"error {n}") for n in range(2000)] * 2
    ended = _activity("stage:3:activity:1:last:query", "failed", failure="ValueError: the end")
    summary = _summarize(
        [_activity(_SCAN, "completed_with_errors"), ended],
        {_SCAN: distinct},
        status="failed",
        failure="Activity task failed; caused by: ValueError: the end",
        failed_by=ended,
    )
    assert summary.groups[-1].message == "ValueError: the end"
    assert summary.total == 4001
    # Causes that do not fit are counted, not built.
    assert built.call_count == workflow_run_errors.MAX_GROUPS


def test_new_spec_fields_do_not_move_the_ones_plugins_pass_by_position():
    def migrate(parameters):
        return parameters

    spec = WorkflowSpec("n", "d", lambda context: {}, True, dict, None, None, (), None, migrate)
    assert spec.migrate_parameters is migrate
    assert spec.item_errors is None


def _dropped(limit, *, intended=False):
    return {"limit": limit, "maximum": 2, "dropped": 1, "intended": intended, "message": f"over {limit}"}


def test_dropped_rows_are_errors_unless_intended_and_the_rows_are_not_read():
    result = {
        "output_id": "x",
        "value": [{"details": {"status": "failed", "error": "a node's own"}}],
        "metadata": {
            "status": "completed_with_errors",
            "rows_dropped": [_dropped("row_limit", intended=True), _dropped("byte_limit")],
        },
    }
    assert _errors(result) == [WorkflowItemError(message="over byte_limit", reason="byte_limit")]


def test_rows_dropped_from_a_steps_input_do_not_hide_its_failure():
    build = "stage:2:activity:1:scan:build_input"
    child = "run:stage:2:activity:1:scan:trivy_image_scan"
    errors = _summarize(
        [
            _activity(build, "completed_with_errors"),
            _activity(child, "failed", failure="boom"),
        ],
        {build: [WorkflowItemError(message="over", reason="row_limit")]},
        status="failed",
        failure="boom",
    )
    # By activity: the run's own failure has the same message.
    assert {(group.activity_id, group.message) for group in errors.groups} >= {(build, "over"), (child, "boom")}
    assert {group.activity for group in errors.groups if group.stage} == {"trivy_image_scan"}
