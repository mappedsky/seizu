"""What a report, space or sub-space becomes in the graph -- and what never does."""

import json

import pytest

from reporting.schema.graph_sync import ReportGraphMetadata
from reporting.schema.space_config import SpaceListItem, SubspaceItem
from reporting.services.graph_sync.projection import project_report, project_space, project_subspace

_NOW = "2026-01-01T00:00:00+00:00"


def _report(scope: str = "public", **overrides) -> ReportGraphMetadata:
    values = {
        "report_id": "r1",
        "name": "CVE overview",
        "version": 3,
        "version_saved_at": _NOW,
        "space_id": "s1",
        "subspace_id": None,
        "scope": scope,
    }
    values.update(overrides)
    return ReportGraphMetadata(**values)


def test_a_private_report_never_projects():
    """A draft in the graph would be readable by everyone with graph access."""
    assert project_report(_report(scope="private")) is None
    assert project_report(None) is None


def test_a_public_report_projects_metadata_only():
    projection = project_report(_report())
    assert projection is not None
    assert projection.props == {
        "report_id": "r1",
        "name": "CVE overview",
        "version": 3,
        "version_saved_at": _NOW,
        "space_id": "s1",
        "subspace_id": None,
        "seizu_dataset": "reports",
        "seizu_content_hash": projection.content_hash,
    }


def test_graph_sync_cannot_read_contents_identities_or_comments():
    """It reads reports through a model that has no field for any of them."""
    fields = set(ReportGraphMetadata.model_fields)
    assert fields == {"report_id", "name", "version", "version_saved_at", "space_id", "subspace_id", "scope"}


def test_the_content_hash_follows_metadata_and_membership():
    base = project_report(_report())
    moved = project_report(_report(space_id="s2"))
    same = project_report(_report())
    assert base is not None and moved is not None and same is not None
    assert base.content_hash == same.content_hash
    assert base.content_hash != moved.content_hash


def test_spaces_and_subspaces_project_without_identities():
    space = SpaceListItem(
        space_id="s1",
        name="Security",
        description="Security reports",
        overview_report_id="private-report",
        created_at=_NOW,
        updated_at=_NOW,
        created_by="author-user-id",
        updated_by="author-user-id",
    )
    projection = project_space(space)
    assert projection is not None
    assert projection.props["name"] == "Security"
    assert "author-user-id" not in json.dumps(projection.props)
    # The overview pointer can name a report the caller cannot see.
    assert "private-report" not in json.dumps(projection.props)

    subspace = SubspaceItem(
        subspace_id="ss1", space_id="s1", name="AWS", created_at=_NOW, updated_at=_NOW, created_by="author-user-id"
    )
    sub = project_subspace(subspace)
    assert sub is not None
    assert sub.props == {**sub.props, "subspace_id": "ss1", "space_id": "s1", "seizu_dataset": "spaces"}
    # Keyed by named ids, never a bare `id`, which reads as Neo4j's own.
    assert projection.props["space_id"] == "s1"
    report = project_report(_report())
    assert report is not None and report.props["report_id"] == report.node_id
    assert all("id" not in p.props for p in (projection, sub, report))
    assert project_space(None) is None and project_subspace(None) is None


# --- Workflows, toolsets, skills, remediations ------------------------------

from reporting.schema.mcp_config import ToolItem, ToolsetListItem  # noqa: E402
from reporting.schema.plugins import PluginListItem, PluginSkillItem  # noqa: E402
from reporting.schema.remediation import RemediationPullRequest  # noqa: E402
from reporting.schema.report_config import ScheduledQueryItem  # noqa: E402
from reporting.services.graph_sync.projection import (  # noqa: E402
    project_plugin,
    project_remediation,
    project_skill,
    project_tool,
    project_toolset,
    project_workflow,
)

_SECRET = "s3cr3t-value"
_AUTHOR = "author-user-id"

#: Exactly the properties each label may carry: what its dataset's text names.
_ALLOWED = {
    "SeizuWorkflow": {
        "workflow_id",
        "name",
        "enabled",
        "version",
        "schedule_type",
        "runs_after_syncs",
        "activity_types",
    },
    "SeizuToolset": {"toolset_id", "name", "description", "enabled", "version"},
    "SeizuTool": {"tool_id", "toolset_id", "name", "description", "enabled", "version"},
    "SeizuPlugin": {"plugin_id", "name", "package_version", "description", "enabled", "revision"},
    "SeizuSkill": {"plugin_skill_id", "plugin_id", "skill_id", "name", "title", "description", "enabled"},
    "SeizuRemediation": {
        "remediation_id",
        "repository",
        "repository_url",
        "pr_number",
        "pr_url",
        "state",
        "ecosystem",
        "package",
        "from_version",
        "to_version",
        "cve_ids",
        "opened_at",
        "workflow_id",
        "superseded_by",
    },
}


def _check(projection) -> dict:
    assert projection is not None
    props = dict(projection.props)
    assert props.pop("seizu_content_hash")
    assert props.pop("seizu_dataset")
    assert set(props) == _ALLOWED[projection.label], projection.label
    assert props[graph_key(projection.label)] == projection.node_id
    dumped = json.dumps(props)
    assert _SECRET not in dumped and _AUTHOR not in dumped, projection.label
    return props


def graph_key(label: str) -> str:
    from reporting.services.graph_sync.graph import NODE_SPECS

    return NODE_SPECS[label].key


def test_a_workflow_carries_its_shape_not_its_queries_or_settings():
    workflow = ScheduledQueryItem(
        scheduled_query_id="w1",
        name="Nightly",
        cypher=f"MATCH (n) WHERE n.k = '{_SECRET}' RETURN n",
        params=[{"name": "token", "value": _SECRET}],
        schedule={"type": "daily", "days_of_week": [0], "hour": 1, "minute": 0},
        watch_scans=[{"grouptype": "CVE"}],
        stages=[
            {"activities": [{"type": "query", "output": "rows", "parameters": {"cypher": _SECRET}}]},
            {"activities": [{"type": "cve_dependency_remediation", "output": "prs", "parameters": {"token": _SECRET}}]},
        ],
        last_errors=[{"error": _SECRET}],
        current_version=3,
        created_at=_NOW,
        updated_at=_NOW,
        created_by=_AUTHOR,
    )
    props = _check(project_workflow(workflow))
    assert props["activity_types"] == ["cve_dependency_remediation", "query"]
    assert (props["schedule_type"], props["runs_after_syncs"], props["version"]) == ("daily", True, 3)
    # A legacy record is a query plus actions; execution normalizes it to stages,
    # and so does the projection.
    legacy = workflow.model_copy(
        update={
            "schedule": None,
            "frequency": 60,
            "watch_scans": [],
            "stages": None,
            "actions": [{"action_type": "log", "action_config": {"log_attrs": [_SECRET]}}],
        }
    )
    props = _check(project_workflow(legacy))
    assert (props["schedule_type"], props["runs_after_syncs"], props["activity_types"]) == (
        "interval",
        False,
        ["log", "query"],
    )
    # Stages execution would refuse project to no activity types, never to raw text.
    broken = workflow.model_copy(
        update={"stages": [{"activities": [{"type": "Not A Registry Name; MATCH (n) DELETE n"}, "junk"]}]}
    )
    assert _check(project_workflow(broken))["activity_types"] == []
    assert project_workflow(None) is None


def test_toolsets_and_tools_carry_no_cypher():
    toolset = ToolsetListItem(
        toolset_id="ts1", name="CVE", description="d", created_at=_NOW, updated_at=_NOW, created_by=_AUTHOR
    )
    _check(project_toolset(toolset))
    tool = ToolItem(
        tool_id="t1",
        toolset_id="ts1",
        name="get_cve",
        cypher=f"MATCH (c:CVE {{id: '{_SECRET}'}}) RETURN c",
        parameters=[{"name": _SECRET, "type": "string"}],
        created_at=_NOW,
        updated_at=_NOW,
        created_by=_AUTHOR,
    )
    assert _check(project_tool(tool))["toolset_id"] == "ts1"
    assert project_toolset(None) is None and project_tool(None) is None


def test_plugins_and_skills_carry_no_instructions():
    plugin = PluginListItem(
        plugin_id="p1",
        name="security",
        description="d",
        diagnostics=[],
        created_at=_NOW,
        updated_at=_NOW,
        created_by=_AUTHOR,
    )
    _check(project_plugin(plugin))
    skill = PluginSkillItem(
        plugin_id="p1",
        skill_id="triage",
        portable_name="triage",
        title="Triage",
        description="d",
        template=f"Use {_SECRET}",
        triggers=[_SECRET],
        allowed_tools=[_SECRET],
        aliases=[_SECRET],
        source_path=f"skills/{_SECRET}/SKILL.md",
    )
    props = _check(project_skill(skill))
    # A skill id is unique only within its plugin.
    assert props["plugin_skill_id"] == "p1/triage"
    assert project_plugin(None) is None and project_skill(None) is None


def test_a_remediation_carries_its_public_facts_only():
    pull_request = RemediationPullRequest(
        remediation_id="m1",
        github_host="github.com",
        repo="acme/api",
        pr_number=7,
        pr_url="https://github.com/acme/api/pull/7",
        head_repo=f"{_SECRET}/api",
        head_branch=_SECRET,
        head_sha=_SECRET,
        package="werkzeug",
        ecosystem="pip",
        from_version="2.0",
        to_version="3.0",
        cve_ids=[" cve-2024-1 ", "CVE-2024-1", "CVE-2023-9", ""],
        creator_user_id=_AUTHOR,
        scheduled_query_id="w1",
        workflow_id=f"temporal:{_SECRET}",
        open_vulnerabilities_cypher=_SECRET,
        created_at=_NOW,
        updated_at=_NOW,
    )
    props = _check(project_remediation(pull_request))
    assert props["repository_url"] == "https://github.com/acme/api"
    assert props["cve_ids"] == ["CVE-2023-9", "CVE-2024-1"]
    # The workflow record that opened it, never the Temporal run id.
    assert props["workflow_id"] == "w1"
    orphan = pull_request.model_copy(update={"scheduled_query_id": ""})
    assert _check(project_remediation(orphan))["workflow_id"] is None
    assert project_remediation(None) is None


def test_every_dataset_label_has_a_projection_contract():
    from reporting.services.graph_sync.datasets import ALL_LABELS

    assert set(_ALLOWED) | {"SeizuReport", "SeizuSpace", "SeizuSubspace"} == ALL_LABELS


def test_the_store_knows_every_remediation_field_the_projection_reads():
    """An update to any other field queues no sync event, so it must not change the node."""
    from reporting.schema.graph_sync import REMEDIATION_SYNCED_FIELDS

    base = RemediationPullRequest(
        remediation_id="m1",
        github_host="github.com",
        repo="acme/api",
        pr_number=7,
        pr_url="https://github.com/acme/api/pull/7",
        package="werkzeug",
        cve_ids=["CVE-2024-1"],
        created_at=_NOW,
        updated_at=_NOW,
    )
    baseline = project_remediation(base)
    assert baseline is not None
    for field, info in RemediationPullRequest.model_fields.items():
        annotation = str(info.annotation)
        if "list" in annotation:
            value: object = ["CVE-2099-1"]
        elif "int" in annotation:
            value = 99
        elif "bool" in annotation:
            value = not bool(getattr(base, field))
        elif "state" in field.lower() and field == "state":
            value = "merged"
        else:
            value = f"changed-{field}"
        changed = project_remediation(base.model_copy(update={field: value}))
        assert changed is not None
        moved = changed.content_hash != baseline.content_hash
        assert moved == (field in REMEDIATION_SYNCED_FIELDS), field


def _plugin_dataset():
    from reporting.workflow_plugins import GraphSyncDataset

    async def read(keys):
        return []

    return GraphSyncDataset(
        name="targets",
        title="Targets",
        description="Targets.",
        label="SeizuExampleTarget",
        key="target",
        properties=("target", "count", "tags"),
        synced=("Targets",),
        never_synced=(),
        read=read,
    )


def test_only_declared_properties_of_a_plugin_record_are_copied():
    from reporting.services.graph_sync.projection import project_plugin_record

    record = {"target": "a", "count": 2, "secret": "s"}
    node = project_plugin_record("example__targets", _plugin_dataset(), record)
    assert (node.label, node.node_id) == ("SeizuExampleTarget", "a")
    assert {k: v for k, v in node.props.items() if k != "seizu_content_hash"} == {
        "target": "a",
        "count": 2,
        "tags": None,
        "seizu_dataset": "example__targets",
    }


@pytest.mark.parametrize("record", [{}, {"target": 1}, {"target": "a", "count": {}}, {"target": "a", "tags": [1]}])
def test_a_plugin_record_the_graph_cannot_hold_is_refused(record):
    from reporting.services.graph_sync.projection import project_plugin_record

    with pytest.raises(ValueError, match="example__targets"):
        project_plugin_record("example__targets", _plugin_dataset(), record)
