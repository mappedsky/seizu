import subprocess
import sys
from types import SimpleNamespace

import pytest
from temporalio import workflow

from reporting.schema.reporting_config import WorkflowActivity
from reporting.services import workflows
from reporting.temporal_workflows import (
    BUILTIN_WORKFLOWS,
    enabled_workflow_names,
    get_enabled_workflow_spec,
    plugin_loader,
    workflow_registry,
)
from reporting.temporal_workflows.plugin_loader import WorkflowPluginError
from reporting.workflow_plugins import API_VERSION, ENTRY_POINT_GROUP, WorkflowPlugin, WorkflowSpec


def _plugin(name: str = "example", *workflow_names: str, **kwargs) -> WorkflowPlugin:
    return WorkflowPlugin(
        name=name,
        api_version=kwargs.pop("api_version", API_VERSION),
        workflows=[
            WorkflowSpec(name=workflow, description="", input_factory=lambda context: {}, requires_rows=False)
            for workflow in workflow_names or (f"{name}_sync",)
        ],
        **kwargs,
    )


def _install(mocker, *values, duplicate: bool = False) -> None:
    def _point(index, value):
        def load():
            if isinstance(value, Exception):
                raise value
            return value

        return SimpleNamespace(name=f"p{index}", value=f"pkg{index}:PLUGIN", load=load)

    points = [_point(index, value) for index, value in enumerate(values)]
    mocker.patch.object(
        plugin_loader.importlib.metadata, "entry_points", return_value=points * 2 if duplicate else points
    )


def test_installed_plugin_workflows_join_the_registry(mocker):
    _install(mocker, _plugin())
    assert set(workflow_registry()) == {*BUILTIN_WORKFLOWS, "example_sync"}
    assert "example_sync" in workflows.activity_definitions()


def test_a_distribution_listed_twice_is_loaded_once(mocker):
    _install(mocker, _plugin(), duplicate=True)
    assert len(plugin_loader.workflow_plugins()) == 1


def test_plugin_workflows_honor_the_enabled_allowlist(mocker):
    _install(mocker, _plugin())
    mocker.patch("reporting.settings.TEMPORAL_ENABLED_WORKFLOWS", ["example_sync"])
    assert enabled_workflow_names() == ["example_sync"]
    mocker.patch("reporting.settings.TEMPORAL_ENABLED_WORKFLOWS", ["agent_chat"])
    assert get_enabled_workflow_spec("example_sync") is None


def test_worker_registrations_come_from_every_plugin(mocker):
    class One: ...

    class Two: ...

    async def act() -> None: ...

    _install(
        mocker,
        _plugin("one", temporal_workflows=lambda: [One]),
        _plugin("two", temporal_workflows=lambda: [Two], temporal_activities=lambda: [act]),
    )
    assert plugin_loader.plugin_temporal_workflows() == [One, Two]
    assert plugin_loader.plugin_temporal_activities() == [act]


@pytest.mark.parametrize(
    ("installed", "message"),
    [
        ([ImportError("no module named boto9")], "could not be imported: no module named boto9"),
        ([object()], "must be a WorkflowPlugin"),
        ([_plugin(api_version=API_VERSION + 1)], "was written for workflow plugin API"),
        ([_plugin("example", "agent_chat")], "which Seizu already defines"),
        ([_plugin("one", "shared"), _plugin("two", "shared")], "which plugin 'one' already defines"),
        ([_plugin("same", "a"), _plugin("same", "b")], "Two workflow plugins are named 'same'"),
        ([_plugin("example", "query")], "invalid workflow name 'query'"),
        ([_plugin("example", "bad:name")], "invalid workflow name 'bad:name'"),
    ],
)
def test_an_unusable_plugin_is_refused_by_name(mocker, installed, message):
    _install(mocker, *installed)
    with pytest.raises(WorkflowPluginError, match=message):
        plugin_loader.workflow_plugins()


def test_stored_parameters_are_migrated_by_the_workflow_that_owns_them(mocker):
    spec = WorkflowSpec(
        name="example_sync",
        description="",
        input_factory=lambda context: {},
        requires_rows=False,
        migrate_parameters=lambda parameters: {"targets": [parameters["target"]]},
    )
    _install(mocker, WorkflowPlugin(name="example", api_version=API_VERSION, workflows=[spec]))
    migrated = workflows._migrate_activity(
        WorkflowActivity(type="workflow", output="out", parameters={"workflow": "example_sync", "target": "a"})
    )
    assert migrated.type == "example_sync"
    assert migrated.parameters == {"targets": ["a"]}


def test_the_registry_package_does_not_import_temporalio():
    """The web process and Temporal's workflow sandbox both import this package."""
    code = (
        "import sys; import reporting.temporal_workflows.plugin_loader; import reporting.workflow_plugins;"
        "sys.exit('temporalio' in sys.modules)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_the_bundled_cartography_plugin_loads(monkeypatch):
    monkeypatch.setattr(plugin_loader, "ENTRY_POINT_GROUP", ENTRY_POINT_GROUP)
    definition = workflows.activity_definitions()["cartography_sync"]
    assert definition["input_required"] is False
    assert {"module_runs", "stop_on_failure", "timeout_minutes"} == {f["name"] for f in definition["config_fields"]}
    names = {workflow._Definition.must_from_class(cls).name for cls in plugin_loader.plugin_temporal_workflows()}
    assert {"cartography_sync", "cartography_module"} <= names
