"""Models for graph sync: which Seizu datasets are copied into the graph."""

from typing import Literal

from pydantic import BaseModel, Field

#: What an outbox row names. ``dataset`` rows ask for a whole dataset to be
#: reconciled (backfilled when enabled, purged when disabled).
GraphSyncEntityType = Literal[
    "report", "space", "subspace", "workflow", "toolset", "tool", "plugin", "remediation", "dataset"
]

#: The RemediationPullRequest fields the graph projection reads. An update that
#: changes none of them queues no sync event; ``projection_test.py`` holds this
#: set equal to what ``project_remediation`` actually depends on.
REMEDIATION_SYNCED_FIELDS: frozenset[str] = frozenset(
    {
        "remediation_id",
        "github_host",
        "repo",
        "pr_number",
        "pr_url",
        "state",
        "ecosystem",
        "package",
        "from_version",
        "to_version",
        "cve_ids",
        "created_at",
        "scheduled_query_id",
        "superseded_by",
    }
)


class GraphSyncEvent(BaseModel):
    """One outbox row: *something* changed, never *what* it changed to.

    The sync re-reads the record's current state when it processes the row, so
    a row carries no content and a stale row can never resurrect old data.
    """

    event_id: int
    #: A GraphSyncEntityType, or the name of a workflow plugin's dataset.
    entity_type: str
    entity_id: str
    attempts: int = 0
    created_at: str


class GraphSyncDatasetState(BaseModel):
    """The stored state of one dataset. A dataset with no row is disabled."""

    dataset: str
    enabled: bool = False
    acknowledged_by: str | None = None
    acknowledged_at: str | None = None
    updated_at: str | None = None
    updated_by: str | None = None
    last_reconciled_at: str | None = None
    last_error: str | None = None
    node_count: int | None = None


class GraphSyncDatasetInfo(GraphSyncDatasetState):
    """A dataset's definition and state, as the admin page shows it."""

    title: str
    description: str
    read_permission: str = Field(description="The permission that guards this dataset's records inside Seizu.")
    labels: list[str] = Field(description="Graph labels this dataset writes.")
    synced: list[str] = Field(description="What is copied into the graph.")
    never_synced: list[str] = Field(description="What is deliberately left out.")
    purge_pending: bool = Field(
        default=False,
        description="Disabled, but its nodes are not yet confirmed removed from the graph.",
    )


class GraphSyncStatus(BaseModel):
    """GET /api/v1/graph-sync."""

    pending_events: int
    reconcile_interval_seconds: int
    graph_readers: list[str] = Field(
        description=(
            "Roles that can read synced nodes through Cypher: those holding query:execute, "
            "or able to author Cypher that others run (reports:write, tools:write)."
        )
    )
    datasets: list[GraphSyncDatasetInfo]


class UpdateGraphSyncDatasetRequest(BaseModel):
    """PUT /api/v1/graph-sync/datasets/{dataset}."""

    enabled: bool
    acknowledge_exposure: bool = Field(
        default=False,
        description=(
            "Must be true to enable a dataset: confirms that every role in graph_readers "
            "may read what the dataset syncs."
        ),
    )


class GraphSyncPassResult(BaseModel):
    """What one sync pass did, for the workflow result and logs."""

    events_seen: int = 0
    events_applied: int = 0
    events_failed: int = 0
    events_dropped: int = 0
    datasets_reconciled: list[str] = Field(default_factory=list)
    aborted: str | None = None


class ReportGraphMetadata(BaseModel):
    """The columns graph sync reads for one report, from one statement."""

    report_id: str
    name: str
    version: int
    version_saved_at: str
    space_id: str | None = None
    subspace_id: str | None = None
    scope: str
