"""The API a workflow plugin is written against.

A workflow plugin is an installed Python distribution that adds code-defined
Temporal workflows to Seizu as top-level activity types. It declares a
:class:`WorkflowPlugin` in the ``seizu.workflow_plugins`` entry point group::

    [project.entry-points."seizu.workflow_plugins"]
    example = "example_plugin:PLUGIN"

Everything a plugin may use is exported here. The rest of ``reporting`` is
internal and changes without notice; :data:`API_VERSION` moves when something
exported here changes incompatibly, and a plugin built for another version is
refused at startup.

Import this module from the plugin's declaration and configuration code only.
The modules holding its workflow classes run inside Temporal's workflow
sandbox and must not import it. See ``docs/root/dev/workflow-plugins.md``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from reporting.schema.report_config import ActionConfigFieldDef
from reporting.temporal_workflows import (
    WorkflowConfigError,
    WorkflowErrors,
    WorkflowInputContext,
    WorkflowItemError,
    WorkflowSpec,
)
from reporting.temporal_workflows.shared import STATUS_COMPLETED, STATUS_COMPLETED_WITH_ERRORS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

__all__ = [
    "API_VERSION",
    "ENTRY_POINT_GROUP",
    "STATUS_COMPLETED",
    "STATUS_COMPLETED_WITH_ERRORS",
    "ActionConfigFieldDef",
    "GraphSyncDataset",
    "GraphSyncLink",
    "WorkflowConfigError",
    "WorkflowErrors",
    "WorkflowInputContext",
    "WorkflowItemError",
    "WorkflowPlugin",
    "WorkflowSpec",
    "database_transaction",
    "enqueue_graph_sync",
]

API_VERSION = 1
ENTRY_POINT_GROUP = "seizu.workflow_plugins"


def _none() -> Sequence[Any]:
    return ()


@dataclass(frozen=True)
class GraphSyncLink:
    """A relationship from a dataset's nodes to nodes of cartography's ontology.

    Each node is linked to every ``label`` node whose ``label_property`` equals its own
    ``property``. Graph sync only matches those nodes, and keeps the links up to date
    as cartography replaces them.
    """

    # ``SEIZU_…``, a different one for each of the dataset's links.
    relationship: str
    property: str
    # An ontology label, such as ``Image``, and one of its ``_ont_…`` properties.
    label: str
    label_property: str


@dataclass(frozen=True)
class GraphSyncDataset:
    """Records of the plugin's own tables that an admin can have copied into the graph.

    Off until an admin enables it on the Graph Sync page. Everyone who can query the
    graph can then read it, so the texts here must say exactly what is copied.
    """

    # Lowercase words joined by single underscores, unique within the plugin.
    name: str
    title: str
    description: str
    # ``Seizu``, the plugin's name in CamelCase, then what a record is:
    # ``SeizuExampleTarget`` for the plugin ``example``.
    label: str
    # The one of ``properties`` that identifies a record. Its values are strings, never empty.
    key: str
    # Everything that is copied. Anything else in a record ``read`` returns is ignored.
    properties: Sequence[str]
    # Shown to the admin who enables the dataset: what is copied, and what is left out.
    synced: Sequence[str]
    never_synced: Sequence[str]
    # The current records with these keys, or every record for None. Leave out those that
    # do not exist or must not be in the graph: their nodes are deleted. Values are
    # strings, numbers, booleans, None or lists of strings. Called only in the Temporal
    # worker, so import the code that reads the database inside it. Stopped after two
    # minutes, and must not block the event loop.
    read: Callable[[Sequence[str] | None], Awaitable[Sequence[Mapping[str, Any]]]]
    links: Sequence[GraphSyncLink] = ()


@dataclass(frozen=True)
class WorkflowPlugin:
    """One plugin's contributions."""

    name: str
    # The ``API_VERSION`` the plugin was written for, as a literal: passing the
    # imported constant would defeat the check.
    api_version: int
    # The activity types shown in the workflow editor. Each ``name`` is the
    # Temporal workflow type it starts, and must be unique across Seizu.
    workflows: Sequence[WorkflowSpec]
    # Called only in the Temporal worker, so the web process does not import
    # workflow code. Return the ``@workflow.defn`` classes, including child
    # workflows, and any ``@activity.defn`` functions to run in that worker.
    temporal_workflows: Callable[[], Sequence[type]] = _none
    temporal_activities: Callable[[], Sequence[Callable[..., Any]]] = _none
    # The import name of a package of Alembic revisions, for a plugin with tables in
    # Seizu's database. The Temporal worker applies them at startup. Every table they
    # create must be named ``plugin_<name>__…``, with this plugin's ``name``.
    database_migrations: str | None = None
    # What graph sync can copy into the graph from those tables.
    graph_sync_datasets: Sequence[GraphSyncDataset] = ()


@asynccontextmanager
async def database_transaction() -> AsyncIterator[AsyncConnection]:
    """A connection to Seizu's PostgreSQL database, in one transaction.

    Commits when the block ends and rolls back if it raises. For a plugin's Temporal
    activities, to use the tables of its own ``database_migrations``; Seizu's tables
    are internal and change without notice. Keep the block short, with no other I/O in
    it: connections come from the pool the rest of the worker uses.
    """
    from reporting.services.report_store.sql import _get_engine

    async with _get_engine().begin() as connection:
        yield connection


async def enqueue_graph_sync(connection: AsyncConnection, plugin: str, dataset: str, keys: Iterable[str]) -> None:
    """Record that these records of a plugin's graph sync dataset changed or were deleted.

    Call it with the connection of the :func:`database_transaction` that changes them, so
    both are committed or neither is. Graph sync then reads the records again. Does nothing
    while graph sync is off. Raises :class:`ValueError` for a key that is not a string or is empty.
    """
    from reporting.services.report_store.sql import enqueue_graph_sync_keys

    await enqueue_graph_sync_keys(connection, graph_sync_dataset_name(plugin, dataset), keys)


def graph_sync_dataset_name(plugin: str, dataset: str) -> str:
    """The name Seizu stores a plugin's dataset under. For Seizu, not for plugins."""
    # The double underscore occurs in neither name, nor in those of Seizu's own datasets.
    return f"{plugin}__{dataset}"
