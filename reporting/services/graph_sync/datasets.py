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
    #: What search requires before it returns this dataset's records.
    read_permission: Permission
    #: Every label this dataset writes. A purge deletes nodes carrying these
    #: labels *and* this dataset's ``seizu_dataset`` value, nothing else.
    labels: tuple[str, ...]
    synced: tuple[str, ...]
    never_synced: tuple[str, ...]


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
        "This installation's deployment id and public URL, on the SeizuInstance node every synced node links to",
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
        "This installation's deployment id and public URL, on the SeizuInstance node every synced node links to",
    ),
    never_synced=(
        "Who created or edited a space",
        "The space's overview report pointer",
        "Sub-space ordering",
    ),
)

DATASETS: dict[str, DatasetDef] = {d.name: d for d in (REPORTS, SPACES)}

#: Every label graph sync may write. Anything it deletes carries one of these.
ALL_LABELS: frozenset[str] = frozenset(label for d in DATASETS.values() for label in d.labels)
