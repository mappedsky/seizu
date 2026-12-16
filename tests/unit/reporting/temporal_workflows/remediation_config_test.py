"""Tests for the cve_dependency_remediation activity config."""

import pytest

from reporting.temporal_workflows import WorkflowInputContext, get_workflow_spec, remediation_config
from reporting.temporal_workflows.shared import CveDependencyRemediationInput


def _build(action_config: dict) -> CveDependencyRemediationInput:
    spec = get_workflow_spec("cve_dependency_remediation")
    assert spec is not None
    built = spec.build_input(
        WorkflowInputContext(
            scheduled_query_id="wf-1",
            creator_user_id="user-1",
            rows=[],
            chat_timeout_seconds=60,
            action_config=action_config,
        )
    )
    assert isinstance(built, CveDependencyRemediationInput)
    return built


def test_the_spec_offers_the_query_and_validates_it_as_cypher():
    spec = get_workflow_spec("cve_dependency_remediation")
    assert spec is not None and spec.config_fields is not None
    (field,) = spec.config_fields()
    assert field.name == "open_vulnerabilities_cypher"
    assert field.type == "text"
    assert field.required is False
    assert field.default == remediation_config.DEFAULT_OPEN_VULNERABILITIES_CYPHER
    assert spec.cypher_config_fields == ("open_vulnerabilities_cypher",)


@pytest.mark.parametrize(
    ("action_config", "expected"),
    [
        ({}, remediation_config.DEFAULT_OPEN_VULNERABILITIES_CYPHER),  # unset: the default
        ({"open_vulnerabilities_cypher": ""}, ""),  # cleared: never close as unneeded
        ({"open_vulnerabilities_cypher": "  RETURN 0  "}, "RETURN 0"),
    ],
)
def test_the_input_carries_the_activitys_query(action_config, expected):
    assert _build(action_config).open_vulnerabilities_cypher == expected


@pytest.mark.parametrize(
    ("value", "error"),
    [(7, "must be a string"), ("x" * 20001, "at most")],
)
def test_config_error_rejects_a_malformed_query(value, error):
    assert error in (remediation_config.config_error({"open_vulnerabilities_cypher": value}) or "")
    with pytest.raises(ValueError, match=error):
        _build({"open_vulnerabilities_cypher": value})


def test_config_error_accepts_unset_and_text():
    assert remediation_config.config_error({}) is None
    assert remediation_config.config_error({"open_vulnerabilities_cypher": "RETURN 1"}) is None
