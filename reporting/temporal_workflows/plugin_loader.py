"""Loads workflow plugins: Seizu's own and those of installed distributions.

Loading imports each plugin's declaration, never its workflow classes, so it is
safe in the web process. An unusable plugin raises rather than being skipped:
its stored workflows would otherwise fail one by one, long after startup.
"""

import importlib.metadata
import importlib.util
import logging
import re
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from reporting import scheduled_query_modules
from reporting.temporal_workflows import BUILTIN_WORKFLOWS, WorkflowSpec
from reporting.workflow_plugins import API_VERSION, ENTRY_POINT_GROUP, GraphSyncDataset, WorkflowPlugin

logger = logging.getLogger(__name__)

# Activity types and action names with their own meaning in a stored workflow.
_RESERVED_NAMES = frozenset({"query", "workflow", "trigger_workflow"})
_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
# Leaves room for table names within PostgreSQL's 63 characters.
_MAX_DATABASE_NAME_CHARS = 32

_GRAPH_PROPERTY_RE = re.compile(r"[a-z][a-z0-9_]*")
_GRAPH_RELATIONSHIP_RE = re.compile(r"SEIZU_[A-Z0-9]+(?:_[A-Z0-9]+)*")
_ONTOLOGY_LABEL_RE = re.compile(r"(?!Seizu)[A-Z][A-Za-z0-9]*")
_ONTOLOGY_PROPERTY_RE = re.compile(r"_ont_[a-z0-9_]+")


class WorkflowPluginError(RuntimeError):
    """An installed workflow plugin cannot be used."""


def _load_entry_points() -> list[tuple[str, object]]:
    loaded: list[tuple[str, object]] = []
    # A distribution found twice on sys.path is listed twice.
    points = {(point.name, point.value): point for point in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP)}
    for (name, value), point in sorted(points.items()):
        source = f"{name} = {value}"
        try:
            loaded.append((source, point.load()))
        except Exception as exc:
            raise WorkflowPluginError(f"Workflow plugin '{source}' could not be imported: {exc}") from exc
    return loaded


def _check(source: str, plugin: object) -> WorkflowPlugin:
    if not isinstance(plugin, WorkflowPlugin):
        raise WorkflowPluginError(f"Workflow plugin '{source}' must be a WorkflowPlugin, not {type(plugin).__name__}")
    if plugin.api_version != API_VERSION:
        raise WorkflowPluginError(
            f"Workflow plugin '{plugin.name}' was written for workflow plugin API {plugin.api_version};"
            f" this Seizu provides {API_VERSION}. Install a matching version of the plugin."
        )
    for spec in plugin.workflows:
        if not _NAME_RE.fullmatch(spec.name) or spec.name in _RESERVED_NAMES:
            raise WorkflowPluginError(f"Workflow plugin '{plugin.name}' has an invalid workflow name '{spec.name}'")
    if plugin.database_migrations is not None and (
        not _NAME_RE.fullmatch(plugin.name) or len(plugin.name) > _MAX_DATABASE_NAME_CHARS
    ):
        raise WorkflowPluginError(
            f"Workflow plugin '{plugin.name}' has database migrations, so its name must be lowercase words joined"
            f" by single underscores, of at most {_MAX_DATABASE_NAME_CHARS} characters"
        )
    if plugin.graph_sync_datasets:
        if not _NAME_RE.fullmatch(plugin.name):
            raise WorkflowPluginError(
                f"Workflow plugin '{plugin.name}' has graph sync datasets, so its name must be lowercase words"
                " joined by single underscores"
            )
        names = [dataset.name for dataset in plugin.graph_sync_datasets]
        if len(set(names)) != len(names):
            raise WorkflowPluginError(f"Workflow plugin '{plugin.name}' has two graph sync datasets of one name")
        for dataset in plugin.graph_sync_datasets:
            if problem := _graph_dataset_problem(plugin.name, dataset):
                raise WorkflowPluginError(
                    f"Workflow plugin '{plugin.name}' has an invalid graph sync dataset '{dataset.name}': {problem}"
                )
    return plugin


def _graph_dataset_problem(plugin_name: str, dataset: GraphSyncDataset) -> str | None:
    """Why ``dataset`` cannot be synced. Its names become Cypher text, so each must match a pattern."""
    prefix = "Seizu" + "".join(word.capitalize() for word in plugin_name.split("_"))
    if not _NAME_RE.fullmatch(dataset.name):
        return "its name must be lowercase words joined by single underscores"
    if not re.fullmatch(rf"{prefix}[A-Za-z0-9]*", dataset.label):
        return f"its label '{dataset.label}' must start with '{prefix}' and have only letters and digits"
    for name in dataset.properties:
        # `id` reads as the database's own element id, and the others are graph sync's.
        if not _GRAPH_PROPERTY_RE.fullmatch(name) or name in ("id", "deployment_id") or name.startswith("seizu_"):
            return f"'{name}' cannot be a property"
    if dataset.key not in dataset.properties:
        return f"its key '{dataset.key}' is not one of its properties"
    if not dataset.synced:
        return "it does not say what is synced"
    for link in dataset.links:
        if not _GRAPH_RELATIONSHIP_RE.fullmatch(link.relationship) or link.relationship == "SEIZU_RESOURCE":
            return f"'{link.relationship}' cannot be a relationship: use a SEIZU_ name of your own"
        if link.property not in dataset.properties:
            return f"it links by '{link.property}', which is not one of its properties"
        # A link to a CVE needs rules of its own (WF-021).
        if not _ONTOLOGY_LABEL_RE.fullmatch(link.label) or link.label == "CVE":
            return f"it cannot link to '{link.label}'"
        if not _ONTOLOGY_PROPERTY_RE.fullmatch(link.label_property):
            return f"it must link to an _ont_ property, not '{link.label_property}'"
    if len({link.relationship for link in dataset.links}) != len(dataset.links):
        return "two of its links have the same relationship"
    return None


@cache
def workflow_plugins() -> tuple[WorkflowPlugin, ...]:
    """Every usable plugin. Raises :class:`WorkflowPluginError` if any is not."""
    plugins: dict[str, WorkflowPlugin] = {}
    owners: dict[str, str] = dict.fromkeys(BUILTIN_WORKFLOWS, "Seizu")
    for source, value in _load_entry_points():
        plugin = _check(source, value)
        if plugin.name in plugins:
            raise WorkflowPluginError(f"Two workflow plugins are named '{plugin.name}'")
        for spec in plugin.workflows:
            if spec.name in owners:
                raise WorkflowPluginError(
                    f"Workflow plugin '{plugin.name}' defines '{spec.name}', which {owners[spec.name]} already defines"
                )
            owners[spec.name] = f"plugin '{plugin.name}'"
        plugins[plugin.name] = plugin
        logger.info(
            "Workflow plugin loaded",
            extra={"plugin": plugin.name, "workflows": [spec.name for spec in plugin.workflows]},
        )
    return tuple(plugins.values())


def check_workflow_plugins() -> None:
    """Raise :class:`WorkflowPluginError` for an unusable plugin or a name used twice.

    For the startup of the web and worker processes. Workflows and activity modules
    are both activity types, so they share one namespace. Disabled workflows count:
    a module named after one would be dispatched as that workflow. Graph labels are
    another.
    """
    from reporting.services.graph_sync.datasets import ALL_LABELS

    # Compared without case, as the names of constraints are made from them.
    labels = {label.lower(): "Seizu" for label in (*ALL_LABELS, "SeizuInstance")}
    for plugin in workflow_plugins():
        for dataset in plugin.graph_sync_datasets:
            if owner := labels.get(dataset.label.lower()):
                raise WorkflowPluginError(
                    f"Workflow plugin '{plugin.name}' syncs to the graph label '{dataset.label}', which {owner}"
                    " already uses"
                )
            labels[dataset.label.lower()] = f"plugin '{plugin.name}'"
    owners = {
        spec.name: f"workflow plugin '{plugin.name}'" for plugin in workflow_plugins() for spec in plugin.workflows
    }
    owners.update(dict.fromkeys(BUILTIN_WORKFLOWS, "Seizu's own workflows"))
    for name, module in scheduled_query_modules.get_configured_action_owners().items():
        if name in owners:
            raise WorkflowPluginError(
                f"Activity type '{name}' is defined by both {owners[name]} and activity module '{module}'"
            )


def plugin_workflow_specs() -> dict[str, WorkflowSpec]:
    return {spec.name: spec for plugin in workflow_plugins() for spec in plugin.workflows}


def _workflow_type(plugin: WorkflowPlugin, cls: object) -> str:
    from temporalio import workflow

    definition = workflow._Definition.from_class(cls) if isinstance(cls, type) else None
    if definition is None or definition.name is None:
        raise WorkflowPluginError(
            f"Workflow plugin '{plugin.name}' registers {cls!r}, which is not a @workflow.defn class"
        )
    return definition.name


def plugin_temporal_workflows() -> list[type]:
    """Workflow classes to register. Imports temporalio: worker process only.

    Raises :class:`WorkflowPluginError` when a plugin's classes cannot be loaded,
    do not include every workflow it declares, or repeat another plugin's.
    """
    classes: list[type] = []
    owners: dict[str, str] = {}
    for plugin in workflow_plugins():
        try:
            registered = list(plugin.temporal_workflows())
        except Exception as exc:
            raise WorkflowPluginError(
                f"Workflow plugin '{plugin.name}' could not load its Temporal workflows: {exc}"
            ) from exc
        names = [_workflow_type(plugin, cls) for cls in registered]
        missing = sorted({spec.name for spec in plugin.workflows} - set(names))
        if missing:
            raise WorkflowPluginError(
                f"Workflow plugin '{plugin.name}' declares {missing} but its temporal_workflows register no"
                f" @workflow.defn class with that name (registered: {sorted(names)})"
            )
        for name in names:
            if name in owners:
                raise WorkflowPluginError(
                    f"Workflow plugin '{plugin.name}' registers Temporal workflow '{name}', which plugin"
                    f" '{owners[name]}' already registers"
                )
            owners[name] = plugin.name
        classes.extend(registered)
    return classes


def plugin_temporal_activities() -> list[Callable[..., Any]]:
    """Activity functions to register. Imports temporalio: worker process only."""
    return [fn for plugin in workflow_plugins() for fn in plugin.temporal_activities()]


def _package_directory(package: str) -> Path:
    spec = importlib.util.find_spec(package)
    if spec is None or not spec.submodule_search_locations:
        raise ValueError(f"there is no package '{package}'")
    return Path(next(iter(spec.submodule_search_locations)))


async def migrate_plugin_databases() -> None:
    """Bring every plugin's tables up to date. Worker process only.

    Raises :class:`WorkflowPluginError` for a plugin whose migrations cannot be
    applied, leaving its tables as they were.
    """
    from reporting.services.report_store.migrations import run_plugin_migrations
    from reporting.services.report_store.sql import _get_engine

    for plugin in workflow_plugins():
        if plugin.database_migrations is None:
            continue
        try:
            versions = _package_directory(plugin.database_migrations)
            # The double underscore cannot occur in a name, so no plugin's prefix
            # starts another's.
            await run_plugin_migrations(_get_engine(), versions, f"plugin_{plugin.name}__")
        except Exception as exc:
            raise WorkflowPluginError(
                f"Workflow plugin '{plugin.name}' could not migrate its database tables: {exc}"
            ) from exc
