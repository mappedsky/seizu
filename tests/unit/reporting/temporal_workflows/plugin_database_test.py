"""Workflow plugins' own tables in Seizu's database (WF-028)."""

import sys

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from reporting import temporal_worker
from reporting.services.report_store import sql as sql_module
from reporting.temporal_workflows import plugin_loader
from reporting.temporal_workflows.plugin_loader import WorkflowPluginError, migrate_plugin_databases
from reporting.workflow_plugins import API_VERSION, WorkflowPlugin, database_transaction

_REVISION = """
import sqlalchemy as sa
from alembic import op

revision = "{revision}"
down_revision = {down}


def upgrade() -> None:
    {upgrade}
"""


def _create(table: str) -> str:
    return f'op.create_table("{table}", sa.Column("id", sa.Integer, primary_key=True))'


@pytest.fixture
async def engine(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seizu.db'}")
    monkeypatch.setattr(sql_module, "_engine", engine)
    async with engine.begin() as connection:
        await connection.execute(sa.text("CREATE TABLE reports (id INTEGER)"))
    yield engine
    await engine.dispose()


@pytest.fixture
def install(tmp_path, monkeypatch, mocker):
    # A space, "%" and "," are what Alembic's configuration could misread in a path.
    root = tmp_path / "site 100%, packages"
    root.mkdir()
    monkeypatch.syspath_prepend(str(root))
    before = set(sys.modules)

    def _install(name: str, *upgrades: str) -> WorkflowPlugin:
        package = f"{name}_migrations_pkg"
        (root / package).mkdir(exist_ok=True)
        (root / package / "__init__.py").touch()
        for number, upgrade in enumerate(upgrades, start=1):
            down = repr(f"{number - 1:04}") if number > 1 else None
            body = _REVISION.format(revision=f"{number:04}", down=down, upgrade=upgrade)
            (root / package / f"{number:04}_step.py").write_text(body)
        return WorkflowPlugin(name=name, api_version=API_VERSION, workflows=[], database_migrations=package)

    yield _install
    for module in set(sys.modules) - before:
        if module.endswith("_migrations_pkg"):
            del sys.modules[module]


def _use(mocker, *plugins: WorkflowPlugin) -> None:
    mocker.patch.object(plugin_loader, "workflow_plugins", return_value=plugins)


async def _tables(engine) -> set[str]:
    async with engine.connect() as connection:
        return set(await connection.run_sync(lambda sync: sa.inspect(sync).get_table_names()))


async def test_each_plugin_has_its_own_history(engine, install, mocker):
    # The same revision ids, in two plugins.
    _use(mocker, install("one", _create("plugin_one__a")), install("two", _create("plugin_two__a")))
    await migrate_plugin_databases()
    await migrate_plugin_databases()
    assert await _tables(engine) == {
        "reports",
        "plugin_one__a",
        "plugin_one__alembic_version",
        "plugin_two__a",
        "plugin_two__alembic_version",
    }


async def test_a_new_version_of_a_plugin_applies_only_its_new_revisions(engine, install, mocker):
    _use(mocker, install("one", _create("plugin_one__a")))
    await migrate_plugin_databases()
    _use(mocker, install("one", _create("plugin_one__a"), _create("plugin_one__b")))
    await migrate_plugin_databases()
    assert {"plugin_one__a", "plugin_one__b"} <= await _tables(engine)


@pytest.mark.parametrize(
    ("upgrade", "table"),
    [
        (_create("scans"), "scans"),
        (_create("plugin_one_more__a"), "plugin_one_more__a"),
        ('op.drop_table("reports")', "reports"),
    ],
)
async def test_a_plugin_that_changes_other_tables_is_refused_by_name(engine, install, mocker, upgrade, table):
    _use(mocker, install("one", upgrade))
    with pytest.raises(WorkflowPluginError, match=rf"plugin 'one' .*\['{table}'\].*'plugin_one__"):
        await migrate_plugin_databases()


async def test_missing_migrations_are_refused_by_name(engine, mocker):
    plugin = WorkflowPlugin(name="one", api_version=API_VERSION, workflows=[], database_migrations="no_such_package")
    _use(mocker, plugin)
    with pytest.raises(WorkflowPluginError, match="plugin 'one' .*no package 'no_such_package'"):
        await migrate_plugin_databases()


@pytest.mark.parametrize("name", ["Example", "a__b", "a-b", "a" * 33])
def test_a_plugin_with_tables_needs_a_name_they_can_carry(name):
    plugin = WorkflowPlugin(name=name, api_version=API_VERSION, workflows=[], database_migrations="x")
    with pytest.raises(WorkflowPluginError, match="has database migrations, so its name"):
        plugin_loader._check("source", plugin)


async def test_a_transaction_commits_or_rolls_back(engine):
    async with database_transaction() as connection:
        await connection.execute(sa.text("INSERT INTO reports VALUES (1)"))
    with pytest.raises(RuntimeError):
        async with database_transaction() as connection:
            await connection.execute(sa.text("INSERT INTO reports VALUES (2)"))
            raise RuntimeError
    async with database_transaction() as connection:
        assert (await connection.execute(sa.text("SELECT id FROM reports"))).scalars().all() == [1]


async def test_the_worker_migrates_plugins_before_it_connects(mocker):
    class Stop(Exception):
        pass

    order = []

    class Resources:
        async def __aenter__(self):
            order.append("report store")

        async def __aexit__(self, *args):
            return None

    async def migrate():
        order.append("plugins")
        raise Stop

    mocker.patch.object(temporal_worker, "_bootstrap")
    mocker.patch.object(temporal_worker, "chat_worker_resources", Resources)
    mocker.patch.object(temporal_worker, "migrate_plugin_databases", migrate)
    connect = mocker.patch.object(temporal_worker, "connect_temporal")
    with pytest.raises(Stop):
        await temporal_worker._run_worker()
    assert order == ["report store", "plugins"]
    connect.assert_not_called()
