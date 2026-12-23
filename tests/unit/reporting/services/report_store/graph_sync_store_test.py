"""The graph sync outbox and dataset switches in the SQL store.

The outbox is written inside each writer's own transaction: these tests check
every report and space write leaves a row, and that a write the store refuses
leaves none.
"""

from unittest.mock import patch

import pytest
from sqlalchemy.pool import NullPool

from reporting.schema.report_config import ReportAccess
from reporting.schema.space_config import SpaceConflictError
from reporting.services.report_store import sql as sql_module
from reporting.services.report_store.sql import SQLModelReportStore

_PUBLIC = ReportAccess(scope="public")
_PRIVATE = ReportAccess(scope="private")


@pytest.fixture(autouse=True)
def reset_engine():
    original = sql_module._engine
    sql_module._engine = None
    yield
    sql_module._engine = original


@pytest.fixture()
async def store(sqlite_schema_engine):
    engine = sqlite_schema_engine("graph-sync.db", poolclass=NullPool)
    with (
        patch("reporting.services.report_store.sql._get_engine", return_value=engine),
        patch("reporting.settings.GRAPH_SYNC_ENABLED", True),
    ):
        yield SQLModelReportStore()
    await engine.dispose()


async def _outbox(store) -> list[tuple[str, str]]:
    return [(e.entity_type, e.entity_id) for e in await store.list_graph_sync_events(1000)]


async def test_every_report_write_queues_the_report(store):
    space = await store.create_space(name="S", description="", created_by="u")
    report = await store.create_report(name="R", created_by="u")
    rid = report.report_id
    await store.save_report_version(rid, {"name": "R", "rows": []}, created_by="u")
    await store.update_report_visibility(rid, updated_by="u", access=_PUBLIC)
    await store.update_report_space(rid, space_id=space.space_id, subspace_id=None, updated_by="u")
    await store.update_report_space(rid, space_id=None, subspace_id=None, updated_by="u")
    await store.delete_report(rid)

    assert await _outbox(store) == [("space", space.space_id)] + [("report", rid)] * 6


async def test_every_space_write_queues_what_it_changed(store):
    space = await store.create_space(name="S", description="", created_by="u")
    sid = space.space_id
    await store.update_space(sid, name="S2", description="d", updated_by="u")
    sub = await store.create_subspace(sid, name="A", created_by="u")
    assert sub is not None
    other = await store.create_subspace(sid, name="B", created_by="u")
    assert other is not None
    await store.update_subspace(sub.subspace_id, name="A2", updated_by="u")
    await store.delete_subspace(sub.subspace_id)
    await store.delete_space(sid)

    assert await _outbox(store) == [
        ("space", sid),
        ("space", sid),
        ("subspace", sub.subspace_id),
        ("subspace", other.subspace_id),
        ("subspace", sub.subspace_id),
        ("subspace", sub.subspace_id),
        # Deleting a space takes its sub-spaces with it.
        ("subspace", other.subspace_id),
        ("space", sid),
    ]


async def test_a_refused_write_queues_nothing(store):
    space = await store.create_space(name="S", description="", created_by="u")
    report = await store.create_report(name="R", created_by="u", access=_PUBLIC, space_id=space.space_id)
    before = await _outbox(store)
    with pytest.raises(SpaceConflictError):
        await store.update_report_visibility(report.report_id, updated_by="u", access=_PRIVATE)
    assert await _outbox(store) == before


async def test_nothing_is_queued_while_graph_sync_is_off(store):
    with patch("reporting.settings.GRAPH_SYNC_ENABLED", False):
        await store.create_report(name="R", created_by="u")
        await store.create_space(name="S", description="", created_by="u")
    assert await store.count_graph_sync_events() == 0


async def test_failed_events_count_attempts_and_delete_removes_only_named_rows(store):
    a = await store.create_report(name="A", created_by="u")
    b = await store.create_report(name="B", created_by="u")
    first, second = await store.list_graph_sync_events(10)
    await store.fail_graph_sync_events([first.event_id], "boom")
    await store.fail_graph_sync_events([first.event_id], "boom again")
    await store.delete_graph_sync_events([second.event_id])

    remaining = await store.list_graph_sync_events(10)
    assert [(e.entity_id, e.attempts) for e in remaining] == [(a.report_id, 2)]
    assert b.report_id not in {e.entity_id for e in remaining}
    assert await store.count_graph_sync_events() == 1


async def test_switching_a_dataset_records_the_acknowledgement_and_queues_a_reconcile(store):
    assert await store.list_graph_sync_datasets() == []
    state = await store.set_graph_sync_dataset("reports", True, "admin-1")
    assert (state.enabled, state.acknowledged_by) == (True, "admin-1")
    assert state.acknowledged_at is not None

    off = await store.set_graph_sync_dataset("reports", False, "admin-2")
    # Disabling keeps who last agreed to the exposure.
    assert (off.enabled, off.acknowledged_by, off.updated_by) == (False, "admin-1", "admin-2")
    assert await _outbox(store) == [("dataset", "reports"), ("dataset", "reports")]


async def test_recording_a_reconcile_never_creates_a_dataset_row(store):
    await store.record_graph_sync_reconcile("spaces", "2026-01-01T00:00:00+00:00", 3, None, enabled=True)
    assert await store.list_graph_sync_datasets() == []

    await store.set_graph_sync_dataset("spaces", True, "admin")
    await store.record_graph_sync_reconcile("spaces", "2026-01-01T00:00:00+00:00", 3, None, enabled=True)
    await store.record_graph_sync_reconcile("spaces", "2026-01-02T00:00:00+00:00", None, "boom", enabled=True)
    (state,) = await store.list_graph_sync_datasets()
    assert (state.node_count, state.last_error, state.last_reconciled_at) == (3, "boom", "2026-01-02T00:00:00+00:00")


async def test_only_a_purge_after_the_dataset_was_disabled_reports_it_empty(store):
    await store.set_graph_sync_dataset("spaces", True, "admin")
    await store.record_graph_sync_reconcile("spaces", "2026-01-01T00:00:00+00:00", 0, None, enabled=True)
    # Changes applied since then may have added nodes.
    assert (await store.set_graph_sync_dataset("spaces", False, "admin")).node_count is None
    # A full check that began before the switch.
    await store.record_graph_sync_reconcile("spaces", "2026-01-01T00:00:00+00:00", 0, None, enabled=True)
    assert (await store.list_graph_sync_datasets())[0].node_count is None
    await store.record_graph_sync_reconcile("spaces", "2026-01-01T00:00:00+00:00", 0, None, enabled=False)
    assert (await store.list_graph_sync_datasets())[0].node_count == 0


async def test_a_plugins_key_that_could_never_be_synced_is_refused(store):
    from reporting.workflow_plugins import database_transaction, enqueue_graph_sync

    async with database_transaction() as connection:
        with pytest.raises(ValueError, match="empty"):
            await enqueue_graph_sync(connection, "example", "targets", ["a", ""])
    assert await store.count_graph_sync_events() == 0


async def test_public_report_graph_metadata_is_current_and_public_only(store):
    public = await store.create_report(name="Public", created_by="u", access=_PUBLIC)
    saved = await store.save_report_version(public.report_id, {"name": "Public", "rows": []}, created_by="u")
    draft = await store.create_report(name="Draft", created_by="u")

    (meta,) = await store.list_public_report_graph_metadata(None, 10)
    assert (meta.report_id, meta.version, meta.scope) == (public.report_id, 2, "public")
    assert meta.version_saved_at == saved.created_at
    assert await store.get_public_report_graph_metadata(public.report_id) == meta
    assert await store.get_public_report_graph_metadata(draft.report_id) is None
    assert await store.get_public_report_graph_metadata("missing") is None


async def test_public_report_graph_metadata_pages_by_id(store):
    ids = sorted(
        [(await store.create_report(name=f"R{n}", created_by="u", access=_PUBLIC)).report_id for n in range(5)]
    )
    first = await store.list_public_report_graph_metadata(None, 2)
    second = await store.list_public_report_graph_metadata(first[-1].report_id, 2)
    rest = await store.list_public_report_graph_metadata(second[-1].report_id, 2)
    assert [m.report_id for m in first + second + rest] == ids


async def test_all_subspaces_spans_spaces(store):
    one = await store.create_space(name="1", description="", created_by="u")
    two = await store.create_space(name="2", description="", created_by="u")
    await store.create_subspace(one.space_id, name="a", created_by="u")
    await store.create_subspace(two.space_id, name="b", created_by="u")
    assert {s.name for s in await store.list_all_subspaces()} == {"a", "b"}


async def test_dataset_switches_are_taken_before_a_backlog_of_edits(store):
    report = await store.create_report(name="R", created_by="u")
    for _ in range(5):
        await store.save_report_version(report.report_id, {"name": "R", "rows": []}, created_by="u")
    await store.set_graph_sync_dataset("reports", enabled=False, updated_by="admin")

    batch = await store.list_graph_sync_events(2)
    assert batch[0].entity_type == "dataset"
    assert batch[1].entity_type == "report"


async def _workflow(store):
    return await store.create_scheduled_query(
        name="W",
        cypher="RETURN 1",
        params=[],
        frequency=None,
        schedule=None,
        watch_scans=[],
        enabled=True,
        actions=[],
        created_by="u",
    )


async def test_every_workflow_write_queues_the_workflow(store):
    workflow = await _workflow(store)
    wid = workflow.scheduled_query_id
    await store.update_scheduled_query(
        wid,
        name="W2",
        cypher="RETURN 2",
        params=[],
        frequency=None,
        schedule=None,
        watch_scans=[],
        enabled=False,
        actions=[],
        updated_by="u",
    )
    await store.delete_scheduled_query(wid)
    assert await _outbox(store) == [("workflow", wid)] * 3


async def test_a_workflow_run_queues_nothing(store):
    """Run state is never synced, so recording a run must not churn the outbox."""
    workflow = await _workflow(store)
    before = await _outbox(store)
    await store.request_scheduled_query_run(workflow.scheduled_query_id)
    assert await _outbox(store) == before


async def test_every_toolset_and_tool_write_queues_what_it_changed(store):
    await store.create_toolset("ts1", name="TS", description="", enabled=True, created_by="u")
    await store.update_toolset("ts1", name="TS2", description="d", enabled=True, updated_by="u")
    await store.create_tool(
        "ts1", "t1", name="a", description="", cypher="RETURN 1", parameters=[], enabled=True, created_by="u"
    )
    await store.create_tool(
        "ts1", "t2", name="b", description="", cypher="RETURN 1", parameters=[], enabled=True, created_by="u"
    )
    await store.update_tool(
        "t1", name="a2", description="", cypher="RETURN 2", parameters=[], enabled=False, updated_by="u"
    )
    await store.delete_tool("t1")
    await store.delete_toolset("ts1")

    assert await _outbox(store) == [
        ("toolset", "ts1"),
        ("toolset", "ts1"),
        ("tool", "t1"),
        ("tool", "t2"),
        ("tool", "t1"),
        ("tool", "t1"),
        # Deleting a toolset takes its tools with it.
        ("tool", "t2"),
        ("toolset", "ts1"),
    ]


async def test_every_plugin_write_queues_the_plugin(store):
    from reporting.schema.mcp_config import SkillItem, SkillsetListItem
    from reporting.services.plugin_packages import legacy_skillset_package

    skillset = SkillsetListItem(
        skillset_id="ir", name="IR", current_version=1, created_at="t", updated_at="t", created_by="u"
    )
    skill = SkillItem(
        skill_id="review",
        skillset_id="ir",
        name="Review",
        description="",
        template="Review it.",
        current_version=1,
        created_at="t",
        updated_at="t",
        created_by="u",
    )
    parsed = legacy_skillset_package(skillset, [skill])
    await store.publish_plugin(
        parsed.plugin_id, parsed.manifest, parsed.files, list(parsed.skills), [], parsed.package_digest, "u"
    )
    await store.set_plugin_enabled(parsed.plugin_id, False, "u")
    await store.set_plugin_skill_enabled(parsed.plugin_id, parsed.skills[0].skill_id, False)
    await store.delete_plugin(parsed.plugin_id)
    assert await _outbox(store) == [("plugin", parsed.plugin_id)] * 4


async def test_a_remediation_update_queues_only_when_a_synced_field_changes(store):
    from reporting.schema.remediation import RemediationPullRequest

    recorded = await store.record_remediation_pull_request(
        RemediationPullRequest(
            remediation_id="m1",
            github_host="github.com",
            repo="acme/api",
            pr_number=1,
            pr_url="https://github.com/acme/api/pull/1",
            package="werkzeug",
            cve_ids=["CVE-2024-1"],
            created_at="t",
            updated_at="t",
        )
    )
    queued = [("remediation", recorded.remediation_id)]
    # CI polling and run bookkeeping change nothing the graph shows.
    await store.update_remediation_pull_request(recorded.remediation_id, {"reconciled_at": "2026-01-01"})
    await store.update_remediation_pull_request(
        recorded.remediation_id, {"ci_state": "failing", "base_sha_seen": "abc"}
    )
    # Writing a synced field's current value back is no change either.
    await store.update_remediation_pull_request(recorded.remediation_id, {"state": "open", "reconciled_at": "x"})
    assert await _outbox(store) == queued
    await store.update_remediation_pull_request(recorded.remediation_id, {"superseded_by": "m2", "reconciled_at": "y"})
    assert await _outbox(store) == queued * 2


async def test_every_remediation_write_queues_the_remediation(store):
    from reporting.schema.remediation import RemediationPullRequest

    recorded = await store.record_remediation_pull_request(
        RemediationPullRequest(
            remediation_id="m1",
            github_host="github.com",
            repo="acme/api",
            pr_number=1,
            pr_url="https://github.com/acme/api/pull/1",
            package="werkzeug",
            cve_ids=["CVE-2024-1"],
            created_at="t",
            updated_at="t",
        )
    )
    await store.update_remediation_pull_request(recorded.remediation_id, {"state": "merged"})
    assert await _outbox(store) == [("remediation", recorded.remediation_id)] * 2


async def test_a_plugins_changes_are_queued_in_its_own_transaction(store):
    from reporting.workflow_plugins import database_transaction, enqueue_graph_sync

    async with database_transaction() as connection:
        await enqueue_graph_sync(connection, "example", "targets", ["a", "b", "a"])
        await enqueue_graph_sync(connection, "example", "targets", [])
    with pytest.raises(RuntimeError):
        async with database_transaction() as connection:
            await enqueue_graph_sync(connection, "example", "targets", ["c"])
            raise RuntimeError
    with patch("reporting.settings.GRAPH_SYNC_ENABLED", False):
        async with database_transaction() as connection:
            await enqueue_graph_sync(connection, "example", "targets", ["d"])
    assert await _outbox(store) == [("example__targets", "a"), ("example__targets", "b")]
    assert [e.attempts for e in await store.list_graph_sync_events(10)] == [0, 0]
