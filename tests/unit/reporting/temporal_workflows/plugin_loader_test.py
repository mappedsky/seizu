import re
import subprocess
import sys
from types import SimpleNamespace

import pytest
from temporalio import workflow

from reporting import temporal_worker
from reporting.app import create_app
from reporting.schema.report_config import ScheduledQueryItem
from reporting.services import workflows
from reporting.temporal_workflows import (
    BUILTIN_WORKFLOWS,
    enabled_workflow_names,
    get_enabled_workflow_spec,
    plugin_loader,
    workflow_registry,
)
from reporting.temporal_workflows.plugin_loader import WorkflowPluginError
from reporting.workflow_plugins import (
    API_VERSION,
    ENTRY_POINT_GROUP,
    GraphSyncDataset,
    GraphSyncLink,
    WorkflowPlugin,
    WorkflowSpec,
)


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


@workflow.defn(name="example_sync")
class _ExampleSync:
    @workflow.run
    async def run(self) -> None: ...


@workflow.defn(name="example_child")
class _ExampleChild:
    @workflow.run
    async def run(self) -> None: ...


@workflow.defn(name="other_sync")
class _OtherSync:
    @workflow.run
    async def run(self) -> None: ...


def test_worker_registrations_come_from_every_plugin(mocker):
    async def act() -> None: ...

    _install(
        mocker,
        _plugin("example", temporal_workflows=lambda: [_ExampleSync, _ExampleChild]),
        _plugin("other", temporal_workflows=lambda: [_OtherSync], temporal_activities=lambda: [act]),
    )
    assert plugin_loader.plugin_temporal_workflows() == [_ExampleSync, _ExampleChild, _OtherSync]
    assert plugin_loader.plugin_temporal_activities() == [act]


def _raise() -> list[type]:
    raise ImportError("no module named boto9")


@pytest.mark.parametrize(
    ("temporal_workflows", "message"),
    [
        (lambda: [], r"plugin 'example' declares \['example_sync'\]"),
        (lambda: [_ExampleChild], r"registered: \['example_child'\]"),
        (lambda: [object], "plugin 'example' registers .* not a @workflow.defn class"),
        (_raise, "plugin 'example' could not load its Temporal workflows: no module named boto9"),
        (lambda: [_ExampleSync, _OtherSync], "which plugin 'other' already"),
    ],
)
def test_a_plugin_whose_registrations_do_not_match_is_refused_by_name(mocker, temporal_workflows, message):
    _install(
        mocker,
        _plugin("other", temporal_workflows=lambda: [_OtherSync]),
        _plugin("example", temporal_workflows=temporal_workflows),
    )
    with pytest.raises(WorkflowPluginError, match=message):
        plugin_loader.plugin_temporal_workflows()


def test_a_plugin_workflow_cannot_take_an_activity_modules_name(mocker):
    _install(mocker, _plugin("example", "log"))
    message = (
        "'log' is defined by both workflow plugin 'example' and activity module 'reporting.scheduled_query_modules.log'"
    )
    with pytest.raises(WorkflowPluginError, match=message):
        plugin_loader.check_workflow_plugins()


def test_an_activity_module_cannot_take_a_built_in_workflows_name(mocker):
    owners = {"agent_chat": "acme.modules.chat"}
    mocker.patch.object(plugin_loader.scheduled_query_modules, "get_configured_action_owners", return_value=owners)
    with pytest.raises(WorkflowPluginError, match="Seizu's own workflows and activity module 'acme.modules.chat'"):
        plugin_loader.check_workflow_plugins()


async def test_both_processes_check_names_at_startup(mocker):
    connect = mocker.patch("reporting.temporal_worker.connect_temporal")
    _install(mocker, _plugin("example", "log"))
    with pytest.raises(WorkflowPluginError, match="'log' is defined by both"):
        await temporal_worker._run_worker()
    connect.assert_not_called()
    web = create_app()
    with pytest.raises(WorkflowPluginError, match="'log' is defined by both"):
        async with web.router.lifespan_context(web):
            pass


async def test_the_temporal_worker_checks_registrations_before_connecting(mocker):
    connect = mocker.patch("reporting.temporal_worker.connect_temporal")
    _install(mocker, _plugin())
    with pytest.raises(WorkflowPluginError, match="declares"):
        await temporal_worker._run_worker()
    connect.assert_not_called()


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


def _install_renaming_plugin(mocker, migrate) -> None:
    spec = WorkflowSpec(
        name="example_sync",
        description="",
        input_factory=lambda context: {},
        requires_rows=False,
        migrate_parameters=migrate,
    )
    _install(mocker, WorkflowPlugin(name="example", api_version=API_VERSION, workflows=[spec]))


def _rename_target(parameters):
    if "target" in parameters:
        parameters["targets"] = [parameters.pop("target")]
    return parameters


def _stored(activity_type: str, parameters: dict) -> ScheduledQueryItem:
    """A record as the store returns it, saved through the current API."""
    now = "2026-01-01T00:00:00+00:00"
    activity = {"type": activity_type, "output": "out", "parameters": parameters}
    return ScheduledQueryItem(
        scheduled_query_id="w1",
        name="example",
        cypher="",
        stages=[{"activities": [activity]}],
        current_version=1,
        created_at=now,
        updated_at=now,
        created_by="u1",
    )


@pytest.mark.parametrize(
    ("activity_type", "parameters"),
    [
        ("example_sync", {"target": "a"}),
        ("example_sync", {"targets": ["a"]}),
        ("workflow", {"workflow": "example_sync", "target": "a"}),
    ],
)
def test_a_saved_workflow_survives_a_parameter_rename(mocker, activity_type, parameters):
    _install_renaming_plugin(mocker, _rename_target)
    item = _stored(activity_type, parameters)
    before = item.model_dump()
    (stage,) = workflows.normalized_stages(item)
    assert [(a.type, a.parameters) for a in stage.activities] == [("example_sync", {"targets": ["a"]})]
    assert item.model_dump() == before


@pytest.mark.parametrize(
    "migrate",
    [lambda parameters: parameters["missing"], lambda parameters: None],
    ids=["raises", "returns nothing"],
)
def test_a_failing_migration_leaves_the_saved_parameters(mocker, migrate):
    _install_renaming_plugin(mocker, migrate)
    (stage,) = workflows.normalized_stages(_stored("example_sync", {"target": "a"}))
    assert stage.activities[0].parameters == {"target": "a"}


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


def test_the_bundled_trivy_plugin_loads(monkeypatch):
    monkeypatch.setattr(plugin_loader, "ENTRY_POINT_GROUP", ENTRY_POINT_GROUP)
    definition = workflows.activity_definitions()["trivy_image_scan"]
    assert definition["input_required"] is True
    # No registry, credential or results location: those are the worker's (WF-027).
    fields = {f["name"] for f in definition["config_fields"]}
    assert fields == {
        "timeout_minutes",
        "rescan_after_hours",
        "full_scan_after_hours",
        "max_rows",
        "drop_extra_rows",
        "query_return_attribute",
    }
    names = {workflow._Definition.must_from_class(cls).name for cls in plugin_loader.plugin_temporal_workflows()}
    assert "trivy_image_scan" in names


async def _read(keys):
    return []


def _dataset(**changes) -> GraphSyncDataset:
    values = {
        "name": "targets",
        "title": "Targets",
        "description": "Targets.",
        "label": "SeizuExampleTarget",
        "key": "digest",
        "properties": ("digest",),
        "synced": ("Digest",),
        "never_synced": (),
        "read": _read,
    }
    return GraphSyncDataset(**(values | changes))


def _link(**changes) -> GraphSyncLink:
    values = {
        "relationship": "SEIZU_TARGETED",
        "property": "digest",
        "label": "Image",
        "label_property": "_ont_digest",
    }
    return GraphSyncLink(**(values | changes))


def test_a_plugins_graph_sync_dataset_is_offered(mocker):
    from reporting.services.graph_sync.datasets import all_datasets

    _install(mocker, _plugin(graph_sync_datasets=[_dataset(links=[_link()])]))
    plugin_loader.check_workflow_plugins()
    definition = all_datasets()["example__targets"]
    assert definition.labels == ("SeizuExampleTarget",)
    assert "'example' workflow plugin" in definition.description
    assert definition.synced[0] == "Digest" and "deployment id" in definition.synced[-1]


@pytest.mark.parametrize(
    ("dataset", "message"),
    [
        (_dataset(name="a__b"), "single underscores"),
        (_dataset(label="CVE"), "must start with 'SeizuExample'"),
        (_dataset(label="SeizuReport"), "must start with 'SeizuExample'"),
        (_dataset(label="SeizuExampleTarget) DETACH DELETE (n"), "only letters and digits"),
        (_dataset(label="SeizuExampleTarget\n"), "only letters and digits"),
        (_dataset(key="name"), "'name' is not one of its properties"),
        (_dataset(key="id", properties=("id",)), "'id' cannot be a property"),
        (_dataset(properties=("digest", "deployment_id")), "'deployment_id' cannot"),
        (_dataset(properties=("digest", "seizu_dataset")), "'seizu_dataset' cannot"),
        (_dataset(properties=("digest", "a b")), "'a b' cannot"),
        (_dataset(synced=()), "does not say what is synced"),
        (_dataset(links=[_link(relationship="AFFECTS")]), "'AFFECTS' cannot be a relationship"),
        (_dataset(links=[_link(relationship="SEIZU_RESOURCE")]), "cannot be a relationship"),
        (_dataset(links=[_link(property="other")]), "links by 'other'"),
        (_dataset(links=[_link(label="CVE")]), "cannot link to 'CVE'"),
        (_dataset(links=[_link(label="SeizuReport")]), "cannot link to 'SeizuReport'"),
        (_dataset(links=[_link(label_property="digest")]), "an _ont_ property"),
        (_dataset(links=[_link(), _link(label="Container")]), "the same relationship"),
    ],
)
def test_an_invalid_graph_sync_dataset_is_refused(mocker, dataset, message):
    _install(mocker, _plugin(graph_sync_datasets=[dataset]))
    with pytest.raises(WorkflowPluginError, match="(?s)plugin 'example' .*" + re.escape(message)):
        plugin_loader.workflow_plugins()


def test_two_datasets_of_one_name_are_refused(mocker):
    _install(mocker, _plugin(graph_sync_datasets=[_dataset(), _dataset(label="SeizuExampleOther")]))
    with pytest.raises(WorkflowPluginError, match="two graph sync datasets"):
        plugin_loader.workflow_plugins()


def test_a_graph_label_belongs_to_one_dataset(mocker):
    clash = _dataset(label="SeizuExampleTARGET", name="more")
    _install(mocker, _plugin(graph_sync_datasets=[_dataset(), clash]))
    with pytest.raises(WorkflowPluginError, match="'SeizuExampleTARGET', which plugin 'example' already uses"):
        plugin_loader.check_workflow_plugins()


def test_a_plugin_cannot_take_one_of_seizus_labels(mocker):
    _install(mocker, _plugin("report", graph_sync_datasets=[_dataset(label="SeizuReport")]))
    with pytest.raises(WorkflowPluginError, match="'SeizuReport', which Seizu already uses"):
        plugin_loader.check_workflow_plugins()
