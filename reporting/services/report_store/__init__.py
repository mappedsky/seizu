import logging
from collections.abc import Collection
from datetime import datetime
from typing import Any, Literal

from reporting.schema.chat import (
    ChatSessionItem,
    ChatStepThinking,
    ChatTurnAdmission,
    ChatTurnCommand,
    ChatTurnEventPage,
    ChatTurnItem,
    IdleChatSession,
    ScheduledChatItem,
    ScheduledChatVersion,
)
from reporting.schema.confirmations import (
    ActionConfirmation,
    ActionConfirmationTarget,
    ConfirmationDecision,
    ConfirmationSource,
)
from reporting.schema.graph_sync import GraphSyncDatasetState, GraphSyncEvent, ReportGraphMetadata
from reporting.schema.mcp_config import (
    ToolItem,
    ToolsetListItem,
    ToolsetVersion,
    ToolVersion,
)
from reporting.schema.model_profiles import ModelProfileItem, ModelProfileVersion
from reporting.schema.plugins import PluginFile, PluginFileInfo, PluginListItem, PluginSkillItem, PluginVersion
from reporting.schema.rbac import RoleItem, RoleVersion
from reporting.schema.remediation import (
    RemediationEvent,
    RemediationFork,
    RemediationPullRequest,
    RemediationPullRequestOrder,
)
from reporting.schema.report_config import (
    QueryHistoryItem,
    QueryHistoryThread,
    ReportAccess,
    ReportListItem,
    ReportVersion,
    ScheduledQueryItem,
    ScheduledQueryVersion,
    User,
)
from reporting.schema.search import (
    ReportSearchResult,
    ResourceKind,
    ResourceSearchResult,
    SearchSuggestion,
    SuggestionKind,
)
from reporting.schema.space_config import SpaceDeleteResult, SpaceListItem, SubspaceItem
from reporting.services.report_store.base import ReportStore

logger = logging.getLogger(__name__)

_store: ReportStore | None = None
_initialized = False


def get_store() -> ReportStore:
    """Return the PostgreSQL report store singleton."""
    global _store
    if _store is None:
        from reporting.services.report_store.sql import SQLModelReportStore

        _store = SQLModelReportStore()
    return _store


# ---------------------------------------------------------------------------
# Module-level convenience functions — delegate to the configured store so
# callers can use ``report_store.list_reports()`` without calling get_store().
# ---------------------------------------------------------------------------


async def initialize() -> None:
    global _initialized
    await get_store().initialize()
    _initialized = True


async def maintain_search_indexes() -> None:
    await get_store().maintain_search_indexes()


async def list_external_mcp_connections(user_id: str) -> list[dict[str, Any]]:
    return await get_store().list_external_mcp_connections(user_id)


async def record_external_mcp_connection(observation: dict[str, Any]) -> None:
    await get_store().record_external_mcp_connection(observation)


async def get_delegated_token(user_id: str, proxy_name: str, resource: str) -> dict[str, Any] | None:
    return await get_store().get_delegated_token(user_id, proxy_name, resource)


async def list_delegated_tokens(user_id: str) -> list[dict[str, Any]]:
    return await get_store().list_delegated_tokens(user_id)


async def list_delegated_tokens_not_under(key_id: str) -> list[dict[str, Any]]:
    return await get_store().list_delegated_tokens_not_under(key_id)


async def put_delegated_token(record: dict[str, Any], *, expected_revision: str | None) -> bool:
    return await get_store().put_delegated_token(record, expected_revision=expected_revision)


async def claim_delegated_token_refresh(
    user_id: str, proxy_name: str, resource: str, *, claimant: str, expires_at: int, now: int
) -> bool:
    return await get_store().claim_delegated_token_refresh(
        user_id, proxy_name, resource, claimant=claimant, expires_at=expires_at, now=now
    )


async def release_delegated_token_refresh(user_id: str, proxy_name: str, resource: str, *, claimant: str) -> None:
    await get_store().release_delegated_token_refresh(user_id, proxy_name, resource, claimant=claimant)


async def delete_delegated_tokens(user_id: str, proxy_name: str | None = None, resource: str | None = None) -> int:
    return await get_store().delete_delegated_tokens(user_id, proxy_name, resource)


async def get_external_mcp_tool_listing(user_id: str, proxy_name: str, fingerprint: str) -> dict[str, Any] | None:
    return await get_store().get_external_mcp_tool_listing(user_id, proxy_name, fingerprint)


async def claim_external_mcp_tool_listing(
    user_id: str,
    proxy_name: str,
    fingerprint: str,
    *,
    claimant: str,
    expires_at: int,
    now: int,
    fetched_before: int,
    failed_before: int,
) -> bool:
    return await get_store().claim_external_mcp_tool_listing(
        user_id,
        proxy_name,
        fingerprint,
        claimant=claimant,
        expires_at=expires_at,
        now=now,
        fetched_before=fetched_before,
        failed_before=failed_before,
    )


async def store_external_mcp_tool_listing(
    user_id: str,
    proxy_name: str,
    fingerprint: str,
    *,
    claimant: str,
    listing_json: str,
    fetched_at: int,
    prune_before: int,
) -> bool:
    return await get_store().store_external_mcp_tool_listing(
        user_id,
        proxy_name,
        fingerprint,
        claimant=claimant,
        listing_json=listing_json,
        fetched_at=fetched_at,
        prune_before=prune_before,
    )


async def release_external_mcp_tool_listing(
    user_id: str, proxy_name: str, fingerprint: str, *, claimant: str, failed_at: int | None, now: int
) -> bool:
    return await get_store().release_external_mcp_tool_listing(
        user_id, proxy_name, fingerprint, claimant=claimant, failed_at=failed_at, now=now
    )


async def delete_external_mcp_tool_listings(user_id: str, proxy_name: str | None = None) -> None:
    await get_store().delete_external_mcp_tool_listings(user_id, proxy_name)


async def get_oauth_client(issuer: str, client_id: str) -> dict[str, Any] | None:
    return await get_store().get_oauth_client(issuer, client_id)


async def find_oauth_client(issuer: str, redirect_uri: str) -> dict[str, Any] | None:
    return await get_store().find_oauth_client(issuer, redirect_uri)


async def list_oauth_clients_not_under(key_id: str) -> list[dict[str, Any]]:
    return await get_store().list_oauth_clients_not_under(key_id)


async def put_oauth_client(record: dict[str, Any]) -> None:
    await get_store().put_oauth_client(record)


async def replace_oauth_client(record: dict[str, Any], *, expected_ciphertext: str) -> bool:
    return await get_store().replace_oauth_client(record, expected_ciphertext=expected_ciphertext)


async def get_remediation_fork(github_host: str, repo: str, fork_owner: str) -> RemediationFork | None:
    return await get_store().get_remediation_fork(github_host, repo, fork_owner)


async def put_remediation_fork(fork: RemediationFork) -> None:
    await get_store().put_remediation_fork(fork)


async def delete_remediation_fork(github_host: str, repo: str, fork_owner: str) -> None:
    await get_store().delete_remediation_fork(github_host, repo, fork_owner)


async def record_remediation_pull_request(pull_request: RemediationPullRequest) -> RemediationPullRequest:
    return await get_store().record_remediation_pull_request(pull_request)


async def get_remediation_pull_request(remediation_id: str) -> RemediationPullRequest | None:
    return await get_store().get_remediation_pull_request(remediation_id)


async def find_remediation_pull_request(github_host: str, repo: str, pr_number: int) -> RemediationPullRequest | None:
    return await get_store().find_remediation_pull_request(github_host, repo, pr_number)


async def list_remediation_pull_requests(
    *,
    github_host: str | None = None,
    repo: str | None = None,
    package: str | None = None,
    states: list[str] | None = None,
    limit: int | None = 500,
    order: RemediationPullRequestOrder = "newest",
) -> list[RemediationPullRequest]:
    return await get_store().list_remediation_pull_requests(
        github_host=github_host, repo=repo, package=package, states=states, limit=limit, order=order
    )


async def update_remediation_pull_request(
    remediation_id: str, changes: dict[str, Any]
) -> RemediationPullRequest | None:
    return await get_store().update_remediation_pull_request(remediation_id, changes)


async def record_remediation_fix_attempt(remediation_id: str, head_sha: str) -> int | None:
    return await get_store().record_remediation_fix_attempt(remediation_id, head_sha)


async def record_remediation_rebase(
    remediation_id: str, base_sha: str, *, conflict: bool
) -> RemediationPullRequest | None:
    return await get_store().record_remediation_rebase(remediation_id, base_sha, conflict=conflict)


async def append_remediation_event(
    remediation_id: str, kind: str, detail: dict[str, Any] | None = None
) -> RemediationEvent:
    return await get_store().append_remediation_event(remediation_id, kind, detail)


async def list_remediation_events(remediation_id: str) -> list[RemediationEvent]:
    return await get_store().list_remediation_events(remediation_id)


async def list_graph_sync_events(limit: int) -> list[GraphSyncEvent]:
    return await get_store().list_graph_sync_events(limit)


async def count_graph_sync_events() -> int:
    return await get_store().count_graph_sync_events()


async def delete_graph_sync_events(event_ids: list[int]) -> None:
    await get_store().delete_graph_sync_events(event_ids)


async def fail_graph_sync_events(event_ids: list[int], error: str) -> None:
    await get_store().fail_graph_sync_events(event_ids, error)


async def list_graph_sync_datasets() -> list[GraphSyncDatasetState]:
    return await get_store().list_graph_sync_datasets()


async def set_graph_sync_dataset(dataset: str, enabled: bool, updated_by: str) -> GraphSyncDatasetState:
    return await get_store().set_graph_sync_dataset(dataset, enabled, updated_by)


async def request_graph_sync_reconcile(dataset: str) -> None:
    await get_store().request_graph_sync_reconcile(dataset)


async def record_graph_sync_reconcile(
    dataset: str,
    reconciled_at: str,
    node_count: int | None,
    error: str | None,
    *,
    enabled: bool,
) -> None:
    await get_store().record_graph_sync_reconcile(dataset, reconciled_at, node_count, error, enabled=enabled)


async def get_public_report_graph_metadata(report_id: str) -> ReportGraphMetadata | None:
    return await get_store().get_public_report_graph_metadata(report_id)


async def list_public_report_graph_metadata(after_report_id: str | None, limit: int) -> list[ReportGraphMetadata]:
    return await get_store().list_public_report_graph_metadata(after_report_id, limit)


async def list_all_subspaces() -> list[SubspaceItem]:
    return await get_store().list_all_subspaces()


def is_initialized() -> bool:
    """Whether the application store completed its startup migrations."""
    return _initialized


def generate_id() -> str:
    """Return a new UUIDv7 identifier from the configured store backend."""
    return get_store().generate_id()


async def list_model_profiles(*, enabled_only: bool = False) -> list[ModelProfileItem]:
    return await get_store().list_model_profiles(enabled_only=enabled_only)


async def get_model_profile(profile_id: str) -> ModelProfileItem | None:
    return await get_store().get_model_profile(profile_id)


async def create_model_profile(data: dict[str, Any], created_by: str) -> ModelProfileItem:
    return await get_store().create_model_profile(data, created_by)


async def update_model_profile(
    profile_id: str,
    data: dict[str, Any],
    updated_by: str,
    comment: str | None = None,
) -> ModelProfileItem | None:
    return await get_store().update_model_profile(profile_id, data, updated_by, comment)


async def delete_model_profile(profile_id: str) -> bool:
    return await get_store().delete_model_profile(profile_id)


async def list_model_profile_versions(profile_id: str) -> list[ModelProfileVersion]:
    return await get_store().list_model_profile_versions(profile_id)


async def get_model_profile_version(profile_id: str, version: int) -> ModelProfileVersion | None:
    return await get_store().get_model_profile_version(profile_id, version)


async def list_reports(user_id: str | None = None) -> list[ReportListItem]:
    return await get_store().list_reports(user_id=user_id)


async def get_report_metadata(report_id: str, user_id: str | None = None) -> ReportListItem | None:
    return await get_store().get_report_metadata(report_id, user_id=user_id)


async def get_report_latest(report_id: str, user_id: str | None = None) -> ReportVersion | None:
    return await get_store().get_report_latest(report_id, user_id=user_id)


async def get_report_version(report_id: str, version: int, user_id: str | None = None) -> ReportVersion | None:
    return await get_store().get_report_version(report_id, version, user_id=user_id)


async def list_report_versions(report_id: str, user_id: str | None = None) -> list[ReportVersion]:
    return await get_store().list_report_versions(report_id, user_id=user_id)


async def create_report(
    name: str,
    created_by: str,
    access: ReportAccess | None = None,
    space_id: str | None = None,
    subspace_id: str | None = None,
) -> ReportListItem:
    return await get_store().create_report(
        name=name,
        created_by=created_by,
        access=access,
        space_id=space_id,
        subspace_id=subspace_id,
    )


async def save_report_version(
    report_id: str,
    config: dict[str, Any],
    created_by: str,
    comment: str | None = None,
    user_id: str | None = None,
) -> ReportVersion | None:
    return await get_store().save_report_version(
        report_id=report_id,
        config=config,
        created_by=created_by,
        comment=comment,
        user_id=user_id,
    )


async def update_report_visibility(
    report_id: str,
    updated_by: str,
    access: ReportAccess | None = None,
) -> ReportListItem | None:
    return await get_store().update_report_visibility(
        report_id=report_id,
        updated_by=updated_by,
        access=access,
    )


async def update_report_space(
    report_id: str,
    space_id: str | None,
    subspace_id: str | None,
    updated_by: str,
    user_id: str | None = None,
) -> ReportListItem | None:
    return await get_store().update_report_space(
        report_id=report_id,
        space_id=space_id,
        subspace_id=subspace_id,
        updated_by=updated_by,
        user_id=user_id,
    )


async def delete_report(report_id: str, user_id: str | None = None) -> bool:
    return await get_store().delete_report(report_id, user_id=user_id)


# ---------------------------------------------------------------------------
# Spaces
# ---------------------------------------------------------------------------


async def list_spaces() -> list[SpaceListItem]:
    return await get_store().list_spaces()


async def get_space(space_id: str) -> SpaceListItem | None:
    return await get_store().get_space(space_id)


async def create_space(name: str, description: str, created_by: str) -> SpaceListItem:
    return await get_store().create_space(name=name, description=description, created_by=created_by)


async def update_space(
    space_id: str,
    name: str,
    description: str,
    updated_by: str,
) -> SpaceListItem | None:
    return await get_store().update_space(
        space_id=space_id,
        name=name,
        description=description,
        updated_by=updated_by,
    )


async def delete_space(space_id: str) -> SpaceDeleteResult:
    return await get_store().delete_space(space_id)


async def set_space_overview(
    space_id: str,
    report_id: str | None,
    updated_by: str,
) -> SpaceListItem | None:
    return await get_store().set_space_overview(
        space_id=space_id,
        report_id=report_id,
        updated_by=updated_by,
    )


async def list_space_reports(space_id: str, user_id: str | None = None) -> list[ReportListItem]:
    return await get_store().list_space_reports(space_id, user_id=user_id)


# ---------------------------------------------------------------------------
# Sub-spaces
# ---------------------------------------------------------------------------


async def list_subspaces(space_id: str) -> list[SubspaceItem]:
    return await get_store().list_subspaces(space_id)


async def get_subspace(subspace_id: str) -> SubspaceItem | None:
    return await get_store().get_subspace(subspace_id)


async def create_subspace(space_id: str, name: str, created_by: str) -> SubspaceItem | None:
    return await get_store().create_subspace(space_id=space_id, name=name, created_by=created_by)


async def update_subspace(subspace_id: str, name: str, updated_by: str) -> SubspaceItem | None:
    return await get_store().update_subspace(subspace_id=subspace_id, name=name, updated_by=updated_by)


async def reorder_subspaces(space_id: str, subspace_ids: list[str]) -> list[SubspaceItem] | None:
    return await get_store().reorder_subspaces(space_id=space_id, subspace_ids=subspace_ids)


async def delete_subspace(subspace_id: str) -> bool:
    return await get_store().delete_subspace(subspace_id)


async def search_reports(
    query: str,
    user_id: str | None,
    limit: int = 10,
    matches_per_report: int = 3,
) -> list[ReportSearchResult]:
    return await get_store().search_reports(query, user_id, limit=limit, matches_per_report=matches_per_report)


async def search_resources(
    query: str,
    user_id: str | None,
    kinds: Collection[ResourceKind],
    limit: int = 25,
) -> list[ResourceSearchResult]:
    return await get_store().search_resources(query, user_id, kinds, limit=limit)


async def suggest(
    query: str,
    user_id: str | None,
    kinds: Collection[SuggestionKind],
    limit: int = 8,
) -> list[SearchSuggestion]:
    return await get_store().suggest(query, user_id, kinds, limit=limit)


async def pin_report(
    report_id: str,
    pinned: bool,
    updated_by: str,
    user_id: str | None = None,
) -> bool:
    return await get_store().pin_report(
        report_id,
        pinned,
        updated_by=updated_by,
        user_id=user_id,
    )


async def get_dashboard_report_id() -> str | None:
    return await get_store().get_dashboard_report_id()


async def set_dashboard_report(report_id: str) -> bool:
    return await get_store().set_dashboard_report(report_id)


async def get_dashboard_report() -> ReportVersion | None:
    return await get_store().get_dashboard_report()


async def get_or_create_user(
    sub: str,
    iss: str,
    email: str | None = None,
    display_name: str | None = None,
    preferred_username: str | None = None,
    role: str | None = None,
) -> User:
    return await get_store().get_or_create_user(
        sub=sub,
        iss=iss,
        email=email,
        display_name=display_name,
        preferred_username=preferred_username,
        role=role,
    )


async def update_user_profile(
    user_id: str,
    email: str | None = None,
    display_name: str | None = None,
    preferred_username: str | None = None,
    token_iat: datetime | None = None,
) -> User:
    return await get_store().update_user_profile(
        user_id=user_id,
        email=email,
        display_name=display_name,
        preferred_username=preferred_username,
        token_iat=token_iat,
    )


async def get_user(user_id: str) -> User | None:
    return await get_store().get_user(user_id)


async def archive_user(user_id: str) -> bool:
    return await get_store().archive_user(user_id)


async def list_scheduled_queries() -> list[ScheduledQueryItem]:
    return await get_store().list_scheduled_queries()


async def get_scheduled_query(sq_id: str) -> ScheduledQueryItem | None:
    return await get_store().get_scheduled_query(sq_id)


async def create_scheduled_query(
    name: str,
    cypher: str,
    params: list[dict[str, Any]],
    frequency: int | None,
    schedule: dict[str, Any] | None,
    watch_scans: list[dict[str, Any]],
    enabled: bool,
    actions: list[dict[str, Any]],
    created_by: str,
    stages: list[dict[str, Any]] | None = None,
    inputs: dict[str, Any] | None = None,
    activities: list[dict[str, Any]] | None = None,
) -> ScheduledQueryItem:
    kwargs: dict[str, Any] = {}
    if stages is not None:
        kwargs["stages"] = stages
    if inputs is not None:
        kwargs["inputs"] = inputs
    if activities is not None:
        kwargs["activities"] = activities
    return await get_store().create_scheduled_query(
        name=name,
        cypher=cypher,
        params=params,
        frequency=frequency,
        schedule=schedule,
        watch_scans=watch_scans,
        enabled=enabled,
        actions=actions,
        created_by=created_by,
        **kwargs,
    )


async def update_scheduled_query(
    sq_id: str,
    name: str,
    cypher: str,
    params: list[dict[str, Any]],
    frequency: int | None,
    schedule: dict[str, Any] | None,
    watch_scans: list[dict[str, Any]],
    enabled: bool,
    actions: list[dict[str, Any]],
    updated_by: str,
    comment: str | None = None,
    stages: list[dict[str, Any]] | None = None,
    inputs: dict[str, Any] | None = None,
    activities: list[dict[str, Any]] | None = None,
) -> ScheduledQueryItem | None:
    kwargs: dict[str, Any] = {}
    if stages is not None:
        kwargs["stages"] = stages
    if inputs is not None:
        kwargs["inputs"] = inputs
    if activities is not None:
        kwargs["activities"] = activities
    return await get_store().update_scheduled_query(
        sq_id=sq_id,
        name=name,
        cypher=cypher,
        params=params,
        frequency=frequency,
        schedule=schedule,
        watch_scans=watch_scans,
        enabled=enabled,
        actions=actions,
        updated_by=updated_by,
        comment=comment,
        **kwargs,
    )


async def set_workflow_schedule_sync_status(
    workflow_id: str,
    status: str,
    *,
    error: str | None = None,
    synced_at: str | None = None,
) -> None:
    await get_store().set_workflow_schedule_sync_status(
        workflow_id,
        status,
        error=error,
        synced_at=synced_at,
    )


async def set_chat_schedule_sync_status(
    sc_id: str,
    status: str,
    *,
    error: str | None = None,
    synced_at: str | None = None,
) -> None:
    await get_store().set_chat_schedule_sync_status(
        sc_id,
        status,
        error=error,
        synced_at=synced_at,
    )


async def acquire_scheduled_query_lock(sq_id: str, expected_last_scheduled_at: str | None) -> bool:
    return await get_store().acquire_scheduled_query_lock(
        sq_id=sq_id, expected_last_scheduled_at=expected_last_scheduled_at
    )


async def record_scheduled_query_result(sq_id: str, status: str, error: str | None = None) -> None:
    await get_store().record_scheduled_query_result(sq_id=sq_id, status=status, error=error)


async def request_scheduled_query_run(sq_id: str) -> str | None:
    return await get_store().request_scheduled_query_run(sq_id)


async def delete_scheduled_query(sq_id: str) -> bool:
    return await get_store().delete_scheduled_query(sq_id)


async def list_scheduled_query_versions(sq_id: str) -> list[ScheduledQueryVersion]:
    return await get_store().list_scheduled_query_versions(sq_id)


async def get_scheduled_query_version(sq_id: str, version: int) -> ScheduledQueryVersion | None:
    return await get_store().get_scheduled_query_version(sq_id, version)


# ---------------------------------------------------------------------------
# Toolset convenience functions
# ---------------------------------------------------------------------------


async def list_toolsets() -> list[ToolsetListItem]:
    return await get_store().list_toolsets()


async def get_toolset(toolset_id: str) -> ToolsetListItem | None:
    return await get_store().get_toolset(toolset_id)


async def create_toolset(
    toolset_id: str,
    name: str,
    description: str,
    enabled: bool,
    created_by: str,
) -> ToolsetListItem:
    return await get_store().create_toolset(
        toolset_id=toolset_id,
        name=name,
        description=description,
        enabled=enabled,
        created_by=created_by,
    )


async def update_toolset(
    toolset_id: str,
    name: str,
    description: str,
    enabled: bool,
    updated_by: str,
    comment: str | None = None,
) -> ToolsetListItem | None:
    return await get_store().update_toolset(
        toolset_id=toolset_id,
        name=name,
        description=description,
        enabled=enabled,
        updated_by=updated_by,
        comment=comment,
    )


async def delete_toolset(toolset_id: str) -> bool:
    return await get_store().delete_toolset(toolset_id)


async def list_toolset_versions(toolset_id: str) -> list[ToolsetVersion]:
    return await get_store().list_toolset_versions(toolset_id)


async def get_toolset_version(toolset_id: str, version: int) -> ToolsetVersion | None:
    return await get_store().get_toolset_version(toolset_id, version)


# ---------------------------------------------------------------------------
# Tool convenience functions
# ---------------------------------------------------------------------------


async def list_tools(toolset_id: str) -> list[ToolItem]:
    return await get_store().list_tools(toolset_id)


async def get_tool(tool_id: str) -> ToolItem | None:
    return await get_store().get_tool(tool_id)


async def create_tool(
    toolset_id: str,
    tool_id: str,
    name: str,
    description: str,
    cypher: str,
    parameters: list[dict[str, Any]],
    enabled: bool,
    created_by: str,
) -> ToolItem | None:
    return await get_store().create_tool(
        toolset_id=toolset_id,
        tool_id=tool_id,
        name=name,
        description=description,
        cypher=cypher,
        parameters=parameters,
        enabled=enabled,
        created_by=created_by,
    )


async def update_tool(
    tool_id: str,
    name: str,
    description: str,
    cypher: str,
    parameters: list[dict[str, Any]],
    enabled: bool,
    updated_by: str,
    comment: str | None = None,
) -> ToolItem | None:
    return await get_store().update_tool(
        tool_id=tool_id,
        name=name,
        description=description,
        cypher=cypher,
        parameters=parameters,
        enabled=enabled,
        updated_by=updated_by,
        comment=comment,
    )


async def delete_tool(tool_id: str) -> bool:
    return await get_store().delete_tool(tool_id)


async def list_tool_versions(tool_id: str) -> list[ToolVersion]:
    return await get_store().list_tool_versions(tool_id)


async def get_tool_version(tool_id: str, version: int) -> ToolVersion | None:
    return await get_store().get_tool_version(tool_id, version)


async def list_enabled_tools() -> list[ToolItem]:
    return await get_store().list_enabled_tools()


async def get_enabled_tool(toolset_id: str, tool_id: str) -> ToolItem | None:
    return await get_store().get_enabled_tool(toolset_id, tool_id)


# ---------------------------------------------------------------------------
# Agent plugin convenience functions
# ---------------------------------------------------------------------------


async def list_plugins() -> list[PluginListItem]:
    return await get_store().list_plugins()


async def get_plugin(plugin_id: str) -> PluginListItem | None:
    return await get_store().get_plugin(plugin_id)


async def publish_plugin(
    plugin_id: str,
    manifest: dict[str, Any],
    files: list[PluginFile],
    skills: list[PluginSkillItem],
    diagnostics: list[dict[str, Any]],
    package_digest: str,
    created_by: str,
    comment: str | None = None,
    expected_revision: int | None = None,
) -> PluginListItem:
    return await get_store().publish_plugin(
        plugin_id,
        manifest,
        files,
        skills,
        diagnostics,
        package_digest,
        created_by,
        comment,
        expected_revision,
    )


async def set_plugin_enabled(plugin_id: str, enabled: bool, updated_by: str) -> PluginListItem | None:
    return await get_store().set_plugin_enabled(plugin_id, enabled, updated_by)


async def delete_plugin(plugin_id: str) -> bool:
    return await get_store().delete_plugin(plugin_id)


async def list_plugin_versions(plugin_id: str) -> list[PluginVersion]:
    return await get_store().list_plugin_versions(plugin_id)


async def list_plugin_files(plugin_id: str, revision: int | None = None) -> list[PluginFileInfo]:
    return await get_store().list_plugin_files(plugin_id, revision)


async def read_plugin_file(plugin_id: str, path: str, revision: int | None = None) -> PluginFile | None:
    return await get_store().read_plugin_file(plugin_id, path, revision)


async def read_plugin_files(
    plugin_id: str, revision: int | None = None, paths: list[str] | None = None
) -> list[PluginFile]:
    return await get_store().read_plugin_files(plugin_id, revision, paths)


async def list_enabled_plugin_skills() -> list[PluginSkillItem]:
    return await get_store().list_enabled_plugin_skills()


async def list_plugin_skills(plugin_id: str) -> list[PluginSkillItem]:
    return await get_store().list_plugin_skills(plugin_id)


async def get_plugin_skill(plugin_id: str, skill_id: str) -> PluginSkillItem | None:
    return await get_store().get_plugin_skill(plugin_id, skill_id)


async def get_enabled_plugin_skill(plugin_id: str, skill_id: str) -> PluginSkillItem | None:
    return await get_store().get_enabled_plugin_skill(plugin_id, skill_id)


async def set_plugin_skill_enabled(plugin_id: str, skill_id: str, enabled: bool) -> PluginSkillItem | None:
    return await get_store().set_plugin_skill_enabled(plugin_id, skill_id, enabled)


async def read_plugin_blob(plugin_id: str, sha256: str) -> PluginFile | None:
    return await get_store().read_plugin_blob(plugin_id, sha256)


# ---------------------------------------------------------------------------
# Query history convenience functions
# ---------------------------------------------------------------------------


async def save_query_history(
    user_id: str, query: str, prompt: str | None = None, thread_id: str | None = None
) -> QueryHistoryItem:
    return await get_store().save_query_history(user_id=user_id, query=query, prompt=prompt, thread_id=thread_id)


async def list_query_history(
    user_id: str, page: int, per_page: int, thread_id: str | None = None, before: str | None = None
) -> tuple[list[QueryHistoryItem], int]:
    return await get_store().list_query_history(
        user_id=user_id, page=page, per_page=per_page, thread_id=thread_id, before=before
    )


async def list_query_history_threads(user_id: str, page: int, per_page: int) -> tuple[list[QueryHistoryThread], int]:
    return await get_store().list_query_history_threads(user_id=user_id, page=page, per_page=per_page)


async def rename_query_history_thread(user_id: str, thread_id: str, title: str) -> QueryHistoryThread | None:
    return await get_store().rename_query_history_thread(user_id=user_id, thread_id=thread_id, title=title)


async def get_query_history_item(user_id: str, history_id: str) -> QueryHistoryItem | None:
    return await get_store().get_query_history_item(user_id=user_id, history_id=history_id)


# ---------------------------------------------------------------------------
# Role convenience functions
# ---------------------------------------------------------------------------


async def list_roles() -> list[RoleItem]:
    return await get_store().list_roles()


async def get_role(role_id: str) -> RoleItem | None:
    return await get_store().get_role(role_id)


async def get_role_by_name(name: str) -> RoleItem | None:
    return await get_store().get_role_by_name(name)


async def create_role(
    name: str,
    description: str,
    permissions: list[str],
    created_by: str,
) -> RoleItem:
    return await get_store().create_role(
        name=name,
        description=description,
        permissions=permissions,
        created_by=created_by,
    )


async def update_role(
    role_id: str,
    name: str,
    description: str,
    permissions: list[str],
    updated_by: str,
    comment: str | None = None,
) -> RoleItem | None:
    return await get_store().update_role(
        role_id=role_id,
        name=name,
        description=description,
        permissions=permissions,
        updated_by=updated_by,
        comment=comment,
    )


async def delete_role(role_id: str) -> bool:
    return await get_store().delete_role(role_id)


async def list_role_versions(role_id: str) -> list[RoleVersion]:
    return await get_store().list_role_versions(role_id)


async def get_role_version(role_id: str, version: int) -> RoleVersion | None:
    return await get_store().get_role_version(role_id, version)


# ---------------------------------------------------------------------------
# Chat session convenience functions
# ---------------------------------------------------------------------------


async def list_chat_sessions(user_id: str, limit: int) -> list[ChatSessionItem]:
    return await get_store().list_chat_sessions(user_id, limit=limit)


async def get_chat_session(user_id: str, thread_id: str) -> ChatSessionItem | None:
    return await get_store().get_chat_session(user_id, thread_id)


async def list_idle_chat_sessions(idle_before: str, limit: int) -> list[IdleChatSession]:
    return await get_store().list_idle_chat_sessions(idle_before, limit)


async def claim_chat_session_for_retirement(user_id: str, thread_id: str, expected_updated_at: str) -> bool:
    return await get_store().claim_chat_session_for_retirement(user_id, thread_id, expected_updated_at)


async def create_chat_session(
    user_id: str,
    title: str,
    origin: str = "interactive",
    scheduled_chat_id: str | None = None,
    model_profile_id: str | None = None,
    model_reasoning_effort: str | None = None,
) -> ChatSessionItem:
    return await get_store().create_chat_session(
        user_id,
        title,
        origin=origin,
        scheduled_chat_id=scheduled_chat_id,
        model_profile_id=model_profile_id,
        model_reasoning_effort=model_reasoning_effort,
    )


async def list_scheduled_chat_sessions(user_id: str, scheduled_chat_id: str, limit: int) -> list[ChatSessionItem]:
    return await get_store().list_scheduled_chat_sessions(user_id, scheduled_chat_id, limit)


async def touch_chat_session(user_id: str, thread_id: str) -> ChatSessionItem | None:
    return await get_store().touch_chat_session(user_id, thread_id)


async def complete_chat_session_run(
    user_id: str,
    thread_id: str,
    status: str,
    errors: list[str],
) -> ChatSessionItem | None:
    return await get_store().complete_chat_session_run(user_id, thread_id, status, errors)


async def update_chat_session_title(user_id: str, thread_id: str, title: str) -> ChatSessionItem | None:
    return await get_store().update_chat_session_title(user_id, thread_id, title)


async def update_chat_session_model_profile(
    user_id: str,
    thread_id: str,
    model_profile_id: str | None,
    model_reasoning_effort: str | None = None,
) -> ChatSessionItem | None:
    return await get_store().update_chat_session_model_profile(
        user_id,
        thread_id,
        model_profile_id,
        model_reasoning_effort,
    )


async def delete_chat_session(user_id: str, thread_id: str) -> bool:
    return await get_store().delete_chat_session(user_id, thread_id)


# ---------------------------------------------------------------------------
# Chat turn event log convenience functions
# ---------------------------------------------------------------------------


async def admit_chat_turn(
    user_id: str,
    thread_id: str,
    message_id: str,
    text_id: str,
    idempotency_key: str,
    command: ChatTurnCommand,
) -> ChatTurnAdmission:
    return await get_store().admit_chat_turn(user_id, thread_id, message_id, text_id, idempotency_key, command)


async def get_active_chat_turn(user_id: str, thread_id: str) -> ChatTurnItem | None:
    return await get_store().get_active_chat_turn(user_id, thread_id)


async def get_chat_turn(turn_id: str, user_id: str | None = None) -> ChatTurnItem | None:
    return await get_store().get_chat_turn(turn_id, user_id=user_id)


async def append_chat_turn_events(turn_id: str, parts_json: str) -> int | None:
    return await get_store().append_chat_turn_events(turn_id, parts_json)


async def put_chat_turn_payload(turn_id: str, payload_id: str, body: str) -> None:
    return await get_store().put_chat_turn_payload(turn_id, payload_id, body)


async def get_chat_turn_payload(turn_id: str, payload_id: str) -> str | None:
    return await get_store().get_chat_turn_payload(turn_id, payload_id)


async def read_chat_turn_events(turn_id: str, after_seq: int, limit: int) -> ChatTurnEventPage | None:
    return await get_store().read_chat_turn_events(turn_id, after_seq, limit)


async def request_chat_turn_cancel(turn_id: str, user_id: str) -> ChatTurnItem | None:
    return await get_store().request_chat_turn_cancel(turn_id, user_id)


async def finish_chat_turn(
    turn_id: str,
    status: Literal["completed", "failed", "canceled", "expired"],
    last_seq: int,
) -> ChatTurnItem | None:
    return await get_store().finish_chat_turn(turn_id, status, last_seq)


async def delete_chat_turn(turn_id: str) -> bool:
    return await get_store().delete_chat_turn(turn_id)


async def list_expired_chat_turns(expired_before: str, limit: int) -> list[str]:
    return await get_store().list_expired_chat_turns(expired_before, limit)


async def save_chat_step_thinking(user_id: str, thread_id: str, run_id: str, entries: list[ChatStepThinking]) -> None:
    await get_store().save_chat_step_thinking(user_id, thread_id, run_id, entries)


async def list_chat_step_thinking(
    user_id: str, thread_id: str, run_ids: list[str]
) -> dict[str, list[ChatStepThinking]]:
    return await get_store().list_chat_step_thinking(user_id, thread_id, run_ids)


# ---------------------------------------------------------------------------
# Scheduled chat convenience functions
# ---------------------------------------------------------------------------


async def list_scheduled_chats(user_id: str | None = None) -> list[ScheduledChatItem]:
    return await get_store().list_scheduled_chats(user_id=user_id)


async def get_scheduled_chat(sc_id: str) -> ScheduledChatItem | None:
    return await get_store().get_scheduled_chat(sc_id)


async def create_scheduled_chat(
    name: str,
    prompt: str,
    schedule: dict[str, Any] | None,
    watch_scans: list[dict[str, Any]],
    enabled: bool,
    created_by: str,
    model_profile_id: str | None = None,
) -> ScheduledChatItem:
    return await get_store().create_scheduled_chat(
        name=name,
        prompt=prompt,
        model_profile_id=model_profile_id,
        schedule=schedule,
        watch_scans=watch_scans,
        enabled=enabled,
        created_by=created_by,
    )


async def update_scheduled_chat(
    sc_id: str,
    name: str,
    prompt: str,
    schedule: dict[str, Any] | None,
    watch_scans: list[dict[str, Any]],
    enabled: bool,
    updated_by: str,
    comment: str | None = None,
    model_profile_id: str | None = None,
) -> ScheduledChatItem | None:
    return await get_store().update_scheduled_chat(
        sc_id=sc_id,
        name=name,
        prompt=prompt,
        model_profile_id=model_profile_id,
        schedule=schedule,
        watch_scans=watch_scans,
        enabled=enabled,
        updated_by=updated_by,
        comment=comment,
    )


async def list_scheduled_chat_versions(sc_id: str) -> list[ScheduledChatVersion]:
    return await get_store().list_scheduled_chat_versions(sc_id)


async def get_scheduled_chat_version(sc_id: str, version: int) -> ScheduledChatVersion | None:
    return await get_store().get_scheduled_chat_version(sc_id, version)


async def delete_scheduled_chat(sc_id: str) -> bool:
    return await get_store().delete_scheduled_chat(sc_id)


async def acquire_scheduled_chat_lock(sc_id: str, expected_last_scheduled_at: str | None) -> bool:
    return await get_store().acquire_scheduled_chat_lock(sc_id, expected_last_scheduled_at)


async def record_scheduled_chat_result(sc_id: str, status: str, error: str | None = None) -> None:
    await get_store().record_scheduled_chat_result(sc_id, status, error=error)


async def request_scheduled_chat_run(sc_id: str) -> str | None:
    return await get_store().request_scheduled_chat_run(sc_id)


# ---------------------------------------------------------------------------
# Action confirmation convenience functions
# ---------------------------------------------------------------------------


async def create_action_confirmation(confirmation: ActionConfirmation) -> ActionConfirmation:
    return await get_store().create_action_confirmation(confirmation)


async def get_action_confirmation(
    confirmation_id: str,
    user_id: str | None = None,
) -> ActionConfirmation | None:
    return await get_store().get_action_confirmation(confirmation_id, user_id=user_id)


async def list_action_confirmations(
    user_id: str,
    source: ConfirmationSource,
    session_key: str,
    status: str | None = None,
) -> list[ActionConfirmation]:
    return await get_store().list_action_confirmations(
        user_id=user_id,
        source=source,
        session_key=session_key,
        status=status,
    )


async def list_batch_action_confirmations(user_id: str, batch_id: str) -> list[ActionConfirmation]:
    return await get_store().list_batch_action_confirmations(user_id=user_id, batch_id=batch_id)


async def decide_action_confirmation(
    confirmation_id: str,
    user_id: str,
    decision: ConfirmationDecision,
    allow_denial_reversal: bool = False,
) -> ActionConfirmation | None:
    return await get_store().decide_action_confirmation(
        confirmation_id=confirmation_id,
        user_id=user_id,
        decision=decision,
        allow_denial_reversal=allow_denial_reversal,
    )


async def count_action_confirmation_denials(
    user_id: str,
    source: ConfirmationSource,
    session_key: str,
    tool_name: str,
    target: ActionConfirmationTarget,
    arguments_hash: str,
) -> tuple[int, int]:
    return await get_store().count_action_confirmation_denials(
        user_id=user_id,
        source=source,
        session_key=session_key,
        tool_name=tool_name,
        target=target,
        arguments_hash=arguments_hash,
    )


async def claim_action_confirmation_for_execution(
    confirmation_id: str,
    user_id: str,
) -> ActionConfirmation | None:
    return await get_store().claim_action_confirmation_for_execution(
        confirmation_id=confirmation_id,
        user_id=user_id,
    )


async def find_action_confirmation_grant(
    user_id: str,
    source: ConfirmationSource,
    session_key: str,
    tool_name: str,
    action: str,
    resource_type: str,
    resource_id: str,
    arguments_hash: str,
    statuses: tuple[str, ...] = ("approved", "denied"),
) -> ActionConfirmation | None:
    return await get_store().find_action_confirmation_grant(
        user_id=user_id,
        source=source,
        session_key=session_key,
        tool_name=tool_name,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        arguments_hash=arguments_hash,
        statuses=statuses,
    )
