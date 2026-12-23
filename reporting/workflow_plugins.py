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

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from reporting.schema.report_config import ActionConfigFieldDef
from reporting.temporal_workflows import WorkflowConfigError, WorkflowInputContext, WorkflowSpec
from reporting.temporal_workflows.shared import STATUS_COMPLETED, STATUS_COMPLETED_WITH_ERRORS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

__all__ = [
    "API_VERSION",
    "ENTRY_POINT_GROUP",
    "STATUS_COMPLETED",
    "STATUS_COMPLETED_WITH_ERRORS",
    "ActionConfigFieldDef",
    "WorkflowConfigError",
    "WorkflowInputContext",
    "WorkflowPlugin",
    "WorkflowSpec",
    "database_transaction",
]

API_VERSION = 1
ENTRY_POINT_GROUP = "seizu.workflow_plugins"


def _none() -> Sequence[Any]:
    return ()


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
