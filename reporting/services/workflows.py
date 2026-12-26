"""Canonical staged workflows, legacy projection, and persistence helpers."""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any

from pydantic import TypeAdapter

from reporting import scheduled_query_modules, settings
from reporting.schema.report_config import (
    ActionConfigFieldDef,
    CreateWorkflowRequest,
    ScheduledQueryItem,
    ScheduledQueryVersion,
    WorkflowItem,
    WorkflowVersion,
)
from reporting.schema.reporting_config import (
    WorkflowActivity,
    WorkflowStage,
)
from reporting.services import model_profiles, report_store, workflow_schedules
from reporting.services.activity_config import config_json_schema, validate_config
from reporting.services.query_validator import validate_query
from reporting.temporal_workflows import (
    enabled_workflow_names,
    get_enabled_workflow_spec,
    get_workflow_spec,
    workflow_registry,
)
from reporting.temporal_workflows.row_limits import DROP_EXTRA_ROWS, without_row_options

logger = logging.getLogger(__name__)

LEGACY_QUERY_OUTPUT = "query"
TRIGGER_WORKFLOW_ACTION = "trigger_workflow"


class WorkflowDefinitionError(ValueError):
    """A submitted workflow definition is invalid."""


class WorkflowNotFoundError(LookupError):
    """A workflow is missing, or (for the legacy scheduled-queries shape) not representable there."""


def _legacy_stages(item: ScheduledQueryItem | ScheduledQueryVersion) -> list[WorkflowStage]:
    if item.inputs is not None or item.activities is not None:
        raise ValueError(
            "This workflow uses the superseded feature-branch inputs/activities shape; recreate or reseed it"
        )
    stages = [
        WorkflowStage(
            activities=[
                WorkflowActivity(
                    type="query",
                    output=LEGACY_QUERY_OUTPUT,
                    parameters={
                        "cypher": item.cypher,
                        "parameters": item.params,
                    },
                )
            ]
        )
    ]
    for position, action in enumerate(item.actions, start=1):
        action_type = str(action.get("action_type", ""))
        parameters = dict(action.get("action_config") or {})
        activity_type = "workflow" if action_type == "temporal" else action_type
        input_name: str | None = LEGACY_QUERY_OUTPUT
        if activity_type == "workflow":
            workflow_name = parameters.get("workflow")
            spec = get_enabled_workflow_spec(workflow_name) if isinstance(workflow_name, str) else None
            if spec is not None and not spec.requires_rows:
                input_name = None
        stages.append(
            WorkflowStage(
                activities=[
                    WorkflowActivity(
                        type=activity_type,
                        input=input_name,
                        output=f"action_{position}",
                        parameters=parameters,
                    )
                ]
            )
        )
    return stages


def _promote_dispatched_activity(activity: WorkflowActivity) -> WorkflowActivity:
    """Read-time migration of the superseded ``workflow`` dispatcher shape.

    Stored activities of ``type: "workflow"`` selected a code-defined workflow
    via a ``workflow`` parameter; those workflows are now top-level activity
    types. Activities without a registered ``workflow`` parameter are returned
    untouched so validation and dispatch report them clearly (an unknown name
    must not become an unknown activity type).
    """
    if activity.type != "workflow":
        return activity
    parameters = dict(activity.parameters)
    workflow_name = parameters.pop("workflow", None)
    spec = get_workflow_spec(workflow_name) if isinstance(workflow_name, str) else None
    if spec is None:
        return activity
    if not spec.requires_rows:
        # The old dispatcher's base schema always exposed max_rows and
        # query_return_attribute, regardless of whether the selected workflow
        # consumed rows, and the frontend defaulted them in. The top-level
        # activity type for a rowless workflow (e.g. agent_chat) has no
        # such fields, so a stray value here would be rejected as an extra
        # input by the strict activity config model.
        parameters.pop("max_rows", None)
        parameters.pop("query_return_attribute", None)
    return activity.model_copy(update={"type": spec.name, "parameters": parameters})


def _migrate_activity(activity: WorkflowActivity) -> WorkflowActivity:
    """Bring a stored activity to the shape its workflow uses now.

    An activity whose migration fails is returned with its stored parameters, for
    validation and dispatch to report: every workflow read passes through here.
    """
    activity = _promote_dispatched_activity(activity)
    spec = get_workflow_spec(activity.type)
    if spec is None or spec.migrate_parameters is None:
        return activity
    try:
        parameters = spec.migrate_parameters(copy.deepcopy(activity.parameters))
        return WorkflowActivity.model_validate({**activity.model_dump(), "parameters": parameters})
    except Exception:
        logger.exception("Could not migrate stored activity parameters", extra={"activity_type": activity.type})
        return activity


def normalized_stages(item: ScheduledQueryItem | ScheduledQueryVersion) -> list[WorkflowStage]:
    if item.stages is not None:
        stages = [WorkflowStage.model_validate(stage) for stage in item.stages]
    else:
        stages = _legacy_stages(item)
    return [
        stage.model_copy(update={"activities": [_migrate_activity(activity) for activity in stage.activities]})
        for stage in stages
    ]


def triggered_workflow_ids(item: ScheduledQueryItem | ScheduledQueryVersion) -> list[str]:
    """Project canonical post-completion triggers from the versioned envelope.

    Canonical workflows already reserve ``actions`` (legacy records use them
    as activity stages), so this keeps the new field versioned on both report
    store backends without introducing a SQL compatibility migration.
    """

    if item.stages is None:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for action in item.actions:
        if action.get("action_type") != TRIGGER_WORKFLOW_ACTION:
            continue
        workflow_id = (action.get("action_config") or {}).get("workflow_id")
        if isinstance(workflow_id, str) and workflow_id and workflow_id not in seen:
            result.append(workflow_id)
            seen.add(workflow_id)
    return result


def _trigger_actions(workflow_ids: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "action_type": TRIGGER_WORKFLOW_ACTION,
            "action_config": {"workflow_id": workflow_id},
        }
        for workflow_id in workflow_ids
    ]


async def _existing_trigger_workflows(
    workflow_ids: list[str],
    *,
    exclude: str | None = None,
) -> list[str]:
    """Drop missing or self-referencing targets at save time, retaining order."""

    candidates = [workflow_id for workflow_id in workflow_ids if workflow_id != exclude]
    records = await asyncio.gather(*(report_store.get_scheduled_query(workflow_id) for workflow_id in candidates))
    return [workflow_id for workflow_id, record in zip(candidates, records, strict=True) if record is not None]


def item_to_workflow(item: ScheduledQueryItem) -> WorkflowItem:
    return WorkflowItem(
        workflow_id=item.scheduled_query_id,
        name=item.name,
        stages=normalized_stages(item),
        trigger_workflows=triggered_workflow_ids(item),
        schedule=item.schedule,
        watch_scans=item.watch_scans,
        enabled=item.enabled,
        current_version=item.current_version,
        created_at=item.created_at,
        updated_at=item.updated_at,
        created_by=item.created_by,
        updated_by=item.updated_by,
        last_run_status=item.last_run_status,
        last_run_at=item.last_run_at,
        last_errors=item.last_errors,
        schedule_sync_status=item.schedule_sync_status,
        schedule_sync_error=item.schedule_sync_error,
        schedule_synced_at=item.schedule_synced_at,
    )


def version_to_workflow(version: ScheduledQueryVersion) -> WorkflowVersion:
    return WorkflowVersion(
        workflow_id=version.scheduled_query_id,
        name=version.name,
        version=version.version,
        stages=normalized_stages(version),
        trigger_workflows=triggered_workflow_ids(version),
        schedule=version.schedule,
        watch_scans=version.watch_scans,
        enabled=version.enabled,
        created_at=version.created_at,
        created_by=version.created_by,
        comment=version.comment,
    )


def _module_description(module: Any, fallback: str) -> str:
    value = getattr(module, "activity_description", None)
    return str(value()) if callable(value) else fallback


def _module_type_schema(module: Any, method: str, fallback: Any) -> dict[str, Any]:
    value = getattr(module, method, None)
    annotation = value() if callable(value) else fallback
    return TypeAdapter(annotation).json_schema()


def _workflow_config_fields(spec: Any) -> list[ActionConfigFieldDef]:
    """Config fields for a code-defined workflow's top-level activity type."""
    fields: list[ActionConfigFieldDef] = []
    if spec.requires_rows:
        fields.extend(
            [
                ActionConfigFieldDef(
                    name="max_rows",
                    label="Max result rows",
                    type="number",
                    required=False,
                    default=settings.TEMPORAL_WORKFLOW_MAX_RESULT_ROWS,
                    minimum=1,
                    maximum=settings.WORKFLOW_QUERY_MAX_ROWS,
                    description="Maximum referenced-output rows passed to the workflow.",
                ),
                ActionConfigFieldDef(
                    name="query_return_attribute",
                    label="Query return attribute",
                    type="string",
                    required=False,
                    default="details",
                    description="Result field containing the data passed to the workflow.",
                ),
            ]
        )
    if spec.config_fields is not None:
        known = {field.name for field in fields}
        fields.extend(field for field in spec.config_fields() if field.name not in known)
    return fields


def _with_drop_extra_rows(fields: list[ActionConfigFieldDef]) -> list[ActionConfigFieldDef]:
    """Add the option that makes a row limit intended, after the limit of an activity that has one."""
    names = [field.name for field in fields]
    if "max_rows" not in names or DROP_EXTRA_ROWS in names:
        return fields
    position = names.index("max_rows") + 1
    # No default, so that the editor does not save the option for those who never touched it.
    option = ActionConfigFieldDef(
        name=DROP_EXTRA_ROWS,
        label="Drop extra rows without an error",
        type="boolean",
        required=False,
        description=(
            "For when only the first rows are wanted. Otherwise a run that drops rows over the"
            " limit completes with errors."
        ),
    )
    return [*fields[:position], option, *fields[position:]]


def activity_definitions() -> dict[str, dict[str, Any]]:
    definitions: dict[str, dict[str, Any]] = {
        "query": {
            "description": "Runs a read-only Cypher query and outputs its rows.",
            "input_required": False,
            "input_schema": {},
            "output_schema": TypeAdapter(list[dict[str, Any]]).json_schema(),
            "config_fields": [
                ActionConfigFieldDef(
                    name="cypher",
                    label="Cypher",
                    type="text",
                    required=True,
                    description="Read-only Cypher to execute.",
                ).model_dump(),
                ActionConfigFieldDef(
                    name="parameters",
                    label="Query parameters",
                    type="parameters",
                    description="Static Cypher parameters; input is reserved for the referenced output.",
                ).model_dump(),
                ActionConfigFieldDef(
                    name="max_rows",
                    label="Max rows",
                    type="number",
                    default=settings.WORKFLOW_QUERY_MAX_ROWS,
                    minimum=1,
                    maximum=settings.WORKFLOW_QUERY_MAX_ROWS,
                    description="Maximum rows retained in the output.",
                ).model_dump(),
            ],
        }
    }
    for name in scheduled_query_modules.get_configured_action_names():
        module = scheduled_query_modules.get_module(name)
        config_fields = [field.model_dump() for field in module.action_config_schema()]
        if not any(field["name"] == "max_rows" for field in config_fields):
            config_fields.append(
                ActionConfigFieldDef(
                    name="max_rows",
                    label="Max input rows",
                    type="number",
                    required=False,
                    minimum=1,
                    maximum=settings.WORKFLOW_QUERY_MAX_ROWS,
                    description="Maximum referenced-output rows passed to this activity.",
                ).model_dump()
            )
        definitions[name] = {
            "description": _module_description(module, f"Runs the {name} activity."),
            "input_required": True,
            "input_schema": _module_type_schema(module, "activity_input_type", list[dict[str, Any]]),
            "output_schema": _module_type_schema(module, "activity_output_type", dict[str, Any]),
            "config_fields": config_fields,
        }
    for name in enabled_workflow_names():
        spec = get_enabled_workflow_spec(name)
        if spec is None:
            continue
        definitions[name] = {
            "description": spec.description,
            "input_required": spec.requires_rows,
            "input_schema": (TypeAdapter(list[dict[str, Any]]).json_schema() if spec.requires_rows else {}),
            "output_schema": TypeAdapter(spec.output_type).json_schema(),
            "config_fields": [field.model_dump() for field in _workflow_config_fields(spec)],
        }
    for name, definition in definitions.items():
        fields = _with_drop_extra_rows(
            [ActionConfigFieldDef.model_validate(field) for field in definition["config_fields"]]
        )
        definition["config_fields"] = [field.model_dump() for field in fields]
        definition["config_schema"] = config_json_schema(fields, name=f"{name.title()}ActivityConfig")
    return definitions


def activity_schemas() -> dict[str, list[ActionConfigFieldDef]]:
    return {
        name: [ActionConfigFieldDef.model_validate(field) for field in definition["config_fields"]]
        for name, definition in activity_definitions().items()
    }


def _activity_validators() -> dict[str, Any]:
    validators = scheduled_query_modules.get_action_validators()
    for name in enabled_workflow_names():
        spec = get_enabled_workflow_spec(name)
        if spec is not None and spec.config_validator is not None:
            validators[name] = spec.config_validator
    return validators


def _query_parameters(activity: WorkflowActivity) -> tuple[list[dict[str, Any]], str | None]:
    raw = activity.parameters.get("parameters", [])
    if not isinstance(raw, list):
        return [], "query parameters must be a list"
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for value in raw:
        if not isinstance(value, dict) or not isinstance(value.get("name"), str):
            return [], "each query parameter requires a name"
        name = value["name"]
        if not name:
            return [], "query parameter names must not be empty"
        if name == "input":
            return [], "query parameter 'input' is reserved for the referenced activity output"
        if name in seen:
            return [], f"duplicate query parameter '{name}'"
        seen.add(name)
        result.append(value)
    return result, None


async def validate_definition(body: CreateWorkflowRequest) -> str | None:
    definitions = activity_definitions()
    validators = _activity_validators()
    for stage_position, stage in enumerate(body.stages, start=1):
        for activity_position, activity in enumerate(stage.activities, start=1):
            label = f"Stage {stage_position} activity {activity_position} ('{activity.type}')"
            definition = definitions.get(activity.type)
            if definition is None:
                return (
                    f"{label} has an unknown type. If a workflow plugin provides it, the plugin is not"
                    f" installed or is disabled. Valid types: {sorted(definitions)}."
                )
            if bool(definition["input_required"]) and activity.input is None:
                return f"{label} requires an input."
            config_fields = [ActionConfigFieldDef.model_validate(field) for field in definition["config_fields"]]
            if error := validate_config(
                activity.parameters,
                config_fields,
                name=f"{activity.type.title()}ActivityConfig",
            ):
                return f"{label}: {error}"
            if activity.type == "query":
                _, error = _query_parameters(activity)
                if error:
                    return f"{label}: {error}."
                cypher = activity.parameters.get("cypher")
                if not isinstance(cypher, str) or not cypher.strip():
                    return f"{label} requires Cypher."
                validation = await validate_query(cypher)
                if validation.has_errors:
                    return f"{label} is invalid: {'; '.join(str(error) for error in validation.errors)}"
            validator = validators.get(activity.type)
            if validator is not None and (error := validator(without_row_options(activity.parameters))):
                return f"{label}: {error}"
            spec = get_enabled_workflow_spec(activity.type)
            for field_name in spec.cypher_config_fields if spec is not None else ():
                value = activity.parameters.get(field_name)
                if isinstance(value, str) and value.strip():
                    validation = await validate_query(value)
                    if validation.has_errors:
                        errors = "; ".join(str(error) for error in validation.errors)
                        return f"{label}: {field_name} is invalid: {errors}"
            if activity.type == "agent_chat" and (profile_id := activity.parameters.get("model_profile_id")):
                try:
                    await model_profiles.resolve(str(profile_id))
                except model_profiles.ModelProfileUnavailable as exc:
                    return f"{label}: {exc}"
    return None


async def create(body: CreateWorkflowRequest, created_by: str) -> WorkflowItem:
    trigger_workflows = await _existing_trigger_workflows(body.trigger_workflows)
    item = await report_store.create_scheduled_query(
        name=body.name,
        cypher="",
        params=[],
        frequency=None,
        schedule=body.schedule.model_dump() if body.schedule else None,
        watch_scans=[value.model_dump() for value in body.watch_scans],
        enabled=body.enabled,
        actions=_trigger_actions(trigger_workflows),
        created_by=created_by,
        stages=[stage.model_dump() for stage in body.stages],
    )
    return item_to_workflow(item)


async def update(workflow_id: str, body: CreateWorkflowRequest, updated_by: str) -> WorkflowItem | None:
    trigger_workflows = await _existing_trigger_workflows(body.trigger_workflows, exclude=workflow_id)
    item = await report_store.update_scheduled_query(
        sq_id=workflow_id,
        name=body.name,
        cypher="",
        params=[],
        frequency=None,
        schedule=body.schedule.model_dump() if body.schedule else None,
        watch_scans=[value.model_dump() for value in body.watch_scans],
        enabled=body.enabled,
        actions=_trigger_actions(trigger_workflows),
        updated_by=updated_by,
        comment=body.comment,
        stages=[stage.model_dump() for stage in body.stages],
    )
    return item_to_workflow(item) if item is not None else None


async def require_existing_item(
    workflow_id: str,
    *,
    legacy_only: bool = False,
) -> ScheduledQueryItem:
    """Return the workflow definition, or raise if missing.

    Mutation is gated purely by RBAC permission (``workflows:write`` /
    ``workflows:delete``), not by who created or last edited the item — any
    permitted user may act on any workflow. ``legacy_only`` additionally
    404s when the item can't be represented in the legacy scheduled-queries
    shape (it already uses canonical-only features).
    """

    item = await report_store.get_scheduled_query(workflow_id)
    if item is None or (legacy_only and not legacy_representable(item)):
        raise WorkflowNotFoundError("Workflow not found")
    return item


async def create_managed(body: CreateWorkflowRequest, owner_user_id: str) -> WorkflowItem:
    if error := await validate_definition(body):
        raise WorkflowDefinitionError(error)
    created = await create(body, owner_user_id)
    await workflow_schedules.reconcile_by_id(created.workflow_id)
    refreshed = await report_store.get_scheduled_query(created.workflow_id)
    return item_to_workflow(refreshed) if refreshed is not None else created


async def update_managed(
    workflow_id: str,
    body: CreateWorkflowRequest,
    owner_user_id: str,
) -> WorkflowItem:
    await require_existing_item(workflow_id)
    if error := await validate_definition(body):
        raise WorkflowDefinitionError(error)
    updated = await update(workflow_id, body, owner_user_id)
    if updated is None:
        raise WorkflowNotFoundError("Workflow not found")
    await workflow_schedules.reconcile_by_id(workflow_id)
    refreshed = await report_store.get_scheduled_query(workflow_id)
    return item_to_workflow(refreshed) if refreshed is not None else updated


async def delete_managed(workflow_id: str) -> None:
    await require_existing_item(workflow_id)
    # Delete the external trigger first. If Temporal is unavailable the stored
    # definition remains, making retry safe and preventing an orphan schedule.
    await workflow_schedules.delete_schedule(workflow_id)
    if not await report_store.delete_scheduled_query(workflow_id):
        raise WorkflowNotFoundError("Workflow not found")


async def run_managed(workflow_id: str) -> tuple[str, str | None]:
    await require_existing_item(workflow_id)
    return await workflow_schedules.run_now(workflow_id)


def legacy_representable(item: ScheduledQueryItem | ScheduledQueryVersion) -> bool:
    return item.stages is None and item.inputs is None and item.activities is None


def project_legacy_item(item: ScheduledQueryItem) -> ScheduledQueryItem:
    return item


def project_legacy_version(version: ScheduledQueryVersion) -> ScheduledQueryVersion:
    return version


def has_code_workflow(item: ScheduledQueryItem | ScheduledQueryVersion) -> bool:
    return any(
        activity.type in workflow_registry() for stage in normalized_stages(item) for activity in stage.activities
    )
