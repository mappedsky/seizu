"""The datasets graph sync can copy into the graph, and what each one carries.

A dataset is the unit an admin enables. Its definition is also its contract:
``synced`` and ``never_synced`` are shown on the admin page before anyone
acknowledges the exposure, so they must describe exactly what the projection
functions in :mod:`reporting.services.graph_sync.projection` write.
"""

from dataclasses import dataclass

from reporting.authnz.permissions import Permission


@dataclass(frozen=True)
class DatasetDef:
    name: str
    title: str
    description: str
    #: The permission that guards this dataset's records inside Seizu.
    read_permission: Permission
    #: Every label this dataset writes. A purge deletes nodes carrying these
    #: labels *and* this dataset's ``seizu_dataset`` value, nothing else.
    labels: tuple[str, ...]
    synced: tuple[str, ...]
    never_synced: tuple[str, ...]


_INSTANCE = "This installation's deployment id and public URL, on the SeizuInstance node every synced node links to"

REPORTS = DatasetDef(
    name="reports",
    title="Reports",
    description=(
        "Public reports' metadata, linked to their spaces. Report contents stay in Seizu's database, "
        "where search applies each user's own access."
    ),
    read_permission=Permission.REPORTS_READ,
    labels=("SeizuReport",),
    synced=(
        "Public reports only, current version only",
        "Report id, name, version number and when that version was saved",
        "Space and sub-space ids, linked to synced spaces",
        _INSTANCE,
    ),
    never_synced=(
        "Private reports (drafts), whoever owns them",
        "Report contents: panels, markdown and Cypher",
        "Earlier versions and version comments",
        "Who created or edited a report",
    ),
)

SPACES = DatasetDef(
    name="spaces",
    title="Spaces",
    description="Spaces and their sub-spaces, linked to the synced reports filed in them.",
    read_permission=Permission.SPACES_READ,
    labels=("SeizuSpace", "SeizuSubspace"),
    synced=(
        "Space id, name and description",
        "Sub-space id, name and the space it belongs to",
        "Links to synced reports filed in each",
        _INSTANCE,
    ),
    never_synced=(
        "Who created or edited a space",
        "The space's overview report pointer",
        "Sub-space ordering",
    ),
)

WORKFLOWS = DatasetDef(
    name="workflows",
    title="Workflows",
    description="Workflow definitions: what kinds of work each runs, never its queries or settings.",
    read_permission=Permission.WORKFLOWS_READ,
    labels=("SeizuWorkflow",),
    synced=(
        "Workflow id, name, whether it is enabled and its version number",
        "Its schedule type, whether it runs after syncs, and the kinds of activity its stages run (such as query)",
        _INSTANCE,
    ),
    never_synced=(
        "Its Cypher, parameters, inputs and activity settings",
        "Run history, run state and errors",
        "Who created or edited a workflow",
    ),
)

TOOLSETS = DatasetDef(
    name="toolsets",
    title="Toolsets",
    description="MCP toolsets and their tools, linked together.",
    read_permission=Permission.TOOLSETS_READ,
    labels=("SeizuToolset", "SeizuTool"),
    synced=(
        "Toolset id, name, description, whether it is enabled and its version number",
        "Tool id, name, description, whether it is enabled, its version number and its toolset",
        _INSTANCE,
    ),
    never_synced=(
        "A tool's Cypher and parameters",
        "Earlier versions",
        "Who created or edited a toolset or tool",
    ),
)

SKILLS = DatasetDef(
    name="skills",
    title="Skills",
    description="Agent plugins and the skills they provide, linked together.",
    read_permission=Permission.PLUGINS_READ,
    labels=("SeizuPlugin", "SeizuSkill"),
    synced=(
        "Plugin id, name, package version, description, whether it is enabled and its revision",
        "Skill id, name, title, description, whether it is enabled and its plugin",
        _INSTANCE,
    ),
    never_synced=(
        "Skill instructions, parameters, triggers and scripts",
        "Package files, manifests and diagnostics",
        "The tools a skill may call",
        "Who published or edited a plugin",
    ),
)

REMEDIATIONS = DatasetDef(
    name="remediations",
    title="Remediations",
    description=(
        "Pull requests opened by CVE remediation, linked to the repository they change, the CVE findings "
        "they address and the workflow that opened them."
    ),
    read_permission=Permission.WORKFLOWS_READ,
    labels=("SeizuRemediation",),
    synced=(
        "Remediation id, repository, pull request number, URL and state, and when it was opened",
        "The package, its ecosystem, the versions it moves from and to, and the CVE ids it addresses",
        "Links to the CodeRepository it changes and to the CVE findings it addresses, from any source "
        "in the ontology, except findings that belong to a different repository",
        "Links to the workflow that opened it and to the pull request that superseded it",
        _INSTANCE,
    ),
    never_synced=(
        "Forks, branches and commit SHAs",
        "CI and merge state, and fix attempts",
        "The query that found the vulnerabilities, and the event log",
        "Who the remediation ran as",
    ),
)

DATASETS: dict[str, DatasetDef] = {d.name: d for d in (REPORTS, SPACES, WORKFLOWS, TOOLSETS, SKILLS, REMEDIATIONS)}

#: Every label graph sync may write. Anything it deletes carries one of these.
ALL_LABELS: frozenset[str] = frozenset(label for d in DATASETS.values() for label in d.labels)
