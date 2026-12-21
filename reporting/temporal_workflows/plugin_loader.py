"""Loads workflow plugins: Seizu's own and those of installed distributions.

Loading imports each plugin's declaration, never its workflow classes, so it is
safe in the web process. An unusable plugin raises rather than being skipped:
its stored workflows would otherwise fail one by one, long after startup.
"""

import importlib.metadata
import logging
import re
from collections.abc import Callable, Sequence
from functools import cache
from typing import Any

from reporting.temporal_workflows import BUILTIN_WORKFLOWS, WorkflowSpec
from reporting.workflow_plugins import API_VERSION, ENTRY_POINT_GROUP, WorkflowPlugin

logger = logging.getLogger(__name__)

# Activity types and action names with their own meaning in a stored workflow.
_RESERVED_NAMES = frozenset({"query", "workflow", "trigger_workflow"})
_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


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
    return plugin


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


def plugin_workflow_specs() -> dict[str, WorkflowSpec]:
    return {spec.name: spec for plugin in workflow_plugins() for spec in plugin.workflows}


def plugin_temporal_workflows() -> list[type]:
    """Workflow classes to register. Imports temporalio: worker process only."""
    classes: Sequence[type] = [cls for plugin in workflow_plugins() for cls in plugin.temporal_workflows()]
    return list(classes)


def plugin_temporal_activities() -> list[Callable[..., Any]]:
    """Activity functions to register. Imports temporalio: worker process only."""
    return [fn for plugin in workflow_plugins() for fn in plugin.temporal_activities()]
