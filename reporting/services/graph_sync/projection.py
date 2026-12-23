"""Turn store records into the nodes graph sync writes. Pure: no I/O.

Each function returns ``None`` for a record that must not be in the graph, and
the caller deletes whatever is there. That decision lives here, next to the
field list, so what qualifies and what is copied are reviewed together. Every
field copied is one the dataset's ``synced`` text names, because that text is
what the admin acknowledged (WF-016).

The graph gets metadata only. Report text is searched in PostgreSQL, where the
caller's own access is applied (STO-018).
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from reporting.schema.graph_sync import ReportGraphMetadata
from reporting.schema.mcp_config import ToolItem, ToolsetListItem
from reporting.schema.plugins import PluginListItem, PluginSkillItem
from reporting.schema.remediation import RemediationPullRequest
from reporting.schema.report_config import ScheduledQueryItem
from reporting.schema.space_config import SpaceListItem, SubspaceItem
from reporting.services.graph_sync.datasets import REMEDIATIONS, REPORTS, SKILLS, SPACES, TOOLSETS, WORKFLOWS
from reporting.workflow_plugins import GraphSyncDataset


@dataclass(frozen=True)
class NodeProjection:
    """One node to upsert, under ``label``, keyed by ``node_id``."""

    label: str
    node_id: str
    props: dict[str, Any]

    @property
    def content_hash(self) -> str:
        return str(self.props["seizu_content_hash"])


def _hashed(label: str, node_id: str, props: dict[str, Any]) -> NodeProjection:
    digest = hashlib.sha256(json.dumps(props, sort_keys=True, default=str).encode()).hexdigest()
    return NodeProjection(label=label, node_id=node_id, props={**props, "seizu_content_hash": digest})


def skill_node_id(plugin_id: str, skill_id: str) -> str:
    """A skill's key in the graph: its id is unique only within its plugin."""
    return f"{plugin_id}/{skill_id}"


def project_report(report: ReportGraphMetadata | None) -> NodeProjection | None:
    """The node a report becomes, or None if it must not be in the graph.

    Only public reports qualify. This re-checks the scope itself rather than
    trusting the caller's query: a private report in the graph would be readable
    by everyone with graph access.
    """
    if report is None or report.scope != "public":
        return None
    return _hashed(
        "SeizuReport",
        report.report_id,
        {
            "report_id": report.report_id,
            "name": report.name,
            "version": report.version,
            "version_saved_at": report.version_saved_at,
            "space_id": report.space_id,
            "subspace_id": report.subspace_id,
            "seizu_dataset": REPORTS.name,
        },
    )


def project_space(space: SpaceListItem | None) -> NodeProjection | None:
    if space is None:
        return None
    return _hashed(
        "SeizuSpace",
        space.space_id,
        {
            "space_id": space.space_id,
            "name": space.name,
            "description": space.description,
            "seizu_dataset": SPACES.name,
        },
    )


def project_subspace(subspace: SubspaceItem | None) -> NodeProjection | None:
    if subspace is None:
        return None
    return _hashed(
        "SeizuSubspace",
        subspace.subspace_id,
        {
            "subspace_id": subspace.subspace_id,
            "name": subspace.name,
            "space_id": subspace.space_id,
            "seizu_dataset": SPACES.name,
        },
    )


#: An activity type is a registry name. Anything else is not copied.
_ACTIVITY_TYPE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _activity_types(workflow: ScheduledQueryItem) -> list[str]:
    """The activity types the workflow runs, as execution sees them; legacy records included."""
    # Imported here: workflows imports the Temporal activities, which import graph sync.
    from reporting.services.workflows import normalized_stages

    try:
        stages = normalized_stages(workflow)
    except ValueError:
        return []
    return sorted(
        {activity.type for stage in stages for activity in stage.activities if _ACTIVITY_TYPE.match(activity.type)}
    )


def project_workflow(workflow: ScheduledQueryItem | None) -> NodeProjection | None:
    """A workflow's definition, without its queries, settings or run state."""
    if workflow is None:
        return None
    schedule_type = workflow.schedule.type if workflow.schedule else ("interval" if workflow.frequency else None)
    return _hashed(
        "SeizuWorkflow",
        workflow.scheduled_query_id,
        {
            "workflow_id": workflow.scheduled_query_id,
            "name": workflow.name,
            "enabled": workflow.enabled,
            "version": workflow.current_version,
            "schedule_type": schedule_type,
            "runs_after_syncs": bool(workflow.watch_scans),
            "activity_types": _activity_types(workflow),
            "seizu_dataset": WORKFLOWS.name,
        },
    )


def project_toolset(toolset: ToolsetListItem | None) -> NodeProjection | None:
    if toolset is None:
        return None
    return _hashed(
        "SeizuToolset",
        toolset.toolset_id,
        {
            "toolset_id": toolset.toolset_id,
            "name": toolset.name,
            "description": toolset.description,
            "enabled": toolset.enabled,
            "version": toolset.current_version,
            "seizu_dataset": TOOLSETS.name,
        },
    )


def project_tool(tool: ToolItem | None) -> NodeProjection | None:
    """A tool's metadata, never its Cypher or parameters."""
    if tool is None:
        return None
    return _hashed(
        "SeizuTool",
        tool.tool_id,
        {
            "tool_id": tool.tool_id,
            "toolset_id": tool.toolset_id,
            "name": tool.name,
            "description": tool.description,
            "enabled": tool.enabled,
            "version": tool.current_version,
            "seizu_dataset": TOOLSETS.name,
        },
    )


def project_plugin(plugin: PluginListItem | None) -> NodeProjection | None:
    if plugin is None:
        return None
    return _hashed(
        "SeizuPlugin",
        plugin.plugin_id,
        {
            "plugin_id": plugin.plugin_id,
            "name": plugin.name,
            "package_version": plugin.package_version,
            "description": plugin.description,
            "enabled": plugin.enabled,
            "revision": plugin.current_revision,
            "seizu_dataset": SKILLS.name,
        },
    )


def project_skill(skill: PluginSkillItem | None) -> NodeProjection | None:
    """A skill's metadata, never its instructions, parameters or scripts."""
    if skill is None:
        return None
    node_id = skill_node_id(skill.plugin_id, skill.skill_id)
    return _hashed(
        "SeizuSkill",
        node_id,
        {
            "plugin_skill_id": node_id,
            "plugin_id": skill.plugin_id,
            "skill_id": skill.skill_id,
            "name": skill.portable_name,
            "title": skill.title,
            "description": skill.description,
            "enabled": skill.enabled,
            "seizu_dataset": SKILLS.name,
        },
    )


def project_remediation(pull_request: RemediationPullRequest | None) -> NodeProjection | None:
    """A remediation pull request's public facts, never its forks, SHAs, CI state or runner."""
    if pull_request is None:
        return None
    return _hashed(
        "SeizuRemediation",
        pull_request.remediation_id,
        {
            "remediation_id": pull_request.remediation_id,
            "repository": pull_request.repo,
            # The ontology's CodeRepository._ont_url, which the link matches on.
            "repository_url": f"https://{pull_request.github_host}/{pull_request.repo}",
            "pr_number": pull_request.pr_number,
            "pr_url": pull_request.pr_url,
            "state": pull_request.state,
            "ecosystem": pull_request.ecosystem,
            "package": pull_request.package,
            "from_version": pull_request.from_version,
            "to_version": pull_request.to_version,
            "cve_ids": sorted({cve.strip().upper() for cve in pull_request.cve_ids if cve.strip()}),
            "opened_at": pull_request.created_at,
            # The workflow record that opened it, which is what SeizuWorkflow is keyed by.
            "workflow_id": pull_request.scheduled_query_id or None,
            "superseded_by": pull_request.superseded_by,
            "seizu_dataset": REMEDIATIONS.name,
        },
    )


def project_plugin_record(name: str, dataset: GraphSyncDataset, record: Mapping[str, Any]) -> NodeProjection:
    """A record of a workflow plugin's dataset, stored as ``name``: its declared properties, and no others.

    Raises ``ValueError`` for a value the graph cannot hold.
    """
    key = record.get(dataset.key)
    if not isinstance(key, str) or not key:
        raise ValueError(f"a record of {name} has no '{dataset.key}'")
    props = {prop: record.get(prop) for prop in dataset.properties}
    for prop, value in props.items():
        is_strings = isinstance(value, list) and all(isinstance(item, str) for item in value)
        if value is not None and not is_strings and not isinstance(value, str | int | float):
            raise ValueError(f"'{prop}' of a record of {name} is a {type(value).__name__}")
    return _hashed(dataset.label, key, {**props, "seizu_dataset": name})
