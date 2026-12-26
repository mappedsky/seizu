# Workflow plugins

A workflow plugin is a Python distribution that adds code-defined
[Temporal](https://temporal.io) workflows to Seizu. Each one appears in the
workflow editor as an activity type, next to the
[built-in workflows](../install/built-in-workflows.md). It is unrelated to the
[agent plugins](../install/agent-plugins.md) that users upload for chat.

## Installing one

**A workflow plugin is Python code that Seizu runs in its web service and Temporal
worker**, with their credentials and access. Install only distributions you trust as
much as Seizu itself, and pin their versions.

Install the distribution into the environment of **both** the web service and
the Temporal worker, and restart them:

```dockerfile
FROM ghcr.io/mappedsky/seizu:<version>
USER root
RUN uv pip install --system example-seizu-plugin==1.2.3
USER seizu
```

There is nothing else to enable: an installed plugin is loaded, subject to
`TEMPORAL_ENABLED_WORKFLOWS`. A plugin that cannot be imported, that was written
for another version of the API, or that reuses the name of an existing workflow
or activity module stops startup with an error naming it. So does one that declares a workflow it does
not implement; only the Temporal worker can check that, so look at its log too.

When a plugin is removed, saved workflows that use it are kept. The editor marks
the activity type as unavailable, and runs fail with `Unknown activity type`
until the plugin is installed again. Any [database tables](#storing-data) it
created are kept too. They are named `plugin_<name>__…`; drop them all,
including `plugin_<name>__alembic_version`, once you no longer need the data.
If an admin has enabled one of its [graph sync datasets](#offering-data-to-graph-sync),
disable it before you remove the plugin, or its nodes stay in the graph.

## Writing one

Declare a `WorkflowPlugin` and point an entry point at it:

```toml
[project.entry-points."seizu.workflow_plugins"]
example = "example_plugin:PLUGIN"
```

```python
# example_plugin/__init__.py
from typing import Any

from reporting.workflow_plugins import (
    ActionConfigFieldDef,
    WorkflowInputContext,
    WorkflowPlugin,
    WorkflowSpec,
)


def _fields() -> list[ActionConfigFieldDef]:
    return [ActionConfigFieldDef(name="target", label="Target", type="string", required=True)]


def _input(context: WorkflowInputContext) -> dict[str, Any]:
    return {"target": context.action_config["target"]}


def _temporal_workflows() -> list[type]:
    from example_plugin.workflows import ExampleSyncWorkflow

    return [ExampleSyncWorkflow]


PLUGIN = WorkflowPlugin(
    name="example",
    api_version=1,
    workflows=[
        WorkflowSpec(
            name="example_sync",
            description="Synchronizes an example target.",
            input_factory=_input,
            requires_rows=False,
            config_fields=_fields,
        )
    ],
    temporal_workflows=_temporal_workflows,
)
```

`WorkflowSpec.name` must be the name the class gives `@workflow.defn`. The Temporal
worker refuses to start otherwise.

Rules:

- **Import only `reporting.workflow_plugins`.** Everything else under
  `reporting` is internal. Write `api_version` as a literal number.
- **Keep workflow classes out of the declaration's imports.** Return them from
  `temporal_workflows`, which only the Temporal worker calls. The module that
  defines them runs in Temporal's workflow sandbox: it must be deterministic,
  and must not import `reporting.workflow_plugins`.
- **Do not list `seizu` as a dependency.** Seizu's image runs from source, so
  there is no installed distribution to satisfy it. `api_version` is what Seizu
  checks. Use it as a development dependency for type checking and tests.
- **`config_fields` and `config_validator` are synchronous** and run in requests.
  Ship what they need inside the plugin: a form that depends on another service
  cannot be shown or saved while that service is down.
- **`migrate_parameters`** rewrites parameters saved in a shape the plugin no
  longer uses, such as after renaming one. It gets a copy of the parameters on
  every read of every saved activity of its type, so return current parameters
  unchanged. If it raises, the error is logged and the saved parameters are used
  as they are.
- **To tell users why a run failed**, raise a non-retryable `ApplicationError` in the
  workflow, or `WorkflowConfigError` in `input_factory` for saved parameters that
  can no longer run. The message is stored on the Seizu workflow, where anyone who
  can read that workflow sees it. Any other error is recorded without its text.
- **To say what went wrong in a run that completed with errors**, return the errors from
  `WorkflowSpec.item_errors`. It gets the validated output that `summarize_output` gets,
  and returns `WorkflowErrors(errors, total)`, with a `WorkflowItemError(message, item, reason)`
  for each error. `item` is what the error is about, such as an image. `reason` is a short
  code, the same for every item with that cause: those are shown as one group. Set `total`
  if the output leaves some errors out, so that they are counted. Without `item_errors`,
  Seizu looks through the output for entries that have an `error`, or whose `status` is
  `failed`, and names each by its `item`, or by its only other text field. The order of
  fields does not matter: Temporal does not keep it. The web service calls it when a run is
  opened, also for runs of older versions. If it raises, Seizu looks for entries instead.
  Versions of Seizu without `item_errors` refuse the argument, so release a plugin that uses
  it for the Seizu version that added it.
- **Read your own settings** from environment variables with a prefix of your
  own.

## Trying it in the dev stack

Seizu's dev stack can run a plugin from its checkout, without a release or a change to
`pyproject.toml`:

```bash
make plugin_enable PLUGIN=../example-seizu-plugin
make down && make up
```

The web service and the Temporal worker then use the checkout, in place of an installed
version of the same distribution if there is one. Several plugins can be enabled at once.
After an edit, run `make plugin_reload`, which restarts both. After changing the plugin's
name, version or entry points, enable it again.

- The plugin runs with the dependencies the image has. One that needs others stops both
  services with an import error.
- Tests run through `docker compose run` use the checkout too.
- An activity worker with an image of its own, such as Trivy's or cartography's, keeps the
  plugin version in that image. To change it as well, build that image and name it in
  `TRIVY_WORKER_IMAGE` or `CARTOGRAPHY_WORKER_IMAGE`.
- The checkout's [database migrations](#storing-data) are applied to the dev database. The
  Temporal worker does not start with a version of the plugin that lacks one of them, so
  before going back, drop the plugin's tables, which deletes their data.

`make plugin_disable PLUGIN=../example-seizu-plugin` goes back to the installed version, and
`make plugin_disable` does so for every plugin. Run `make down && make up` to apply it.

## Storing data

A plugin can keep tables in Seizu's PostgreSQL database. Put
[Alembic](https://alembic.sqlalchemy.org) revisions in a package of their own, include
it in the wheel, and name it in the declaration, with the activities that use the tables:

```python
def _temporal_activities():
    from example_plugin.activities import forget_target

    return [forget_target]


PLUGIN = WorkflowPlugin(
    name="example",
    # ... the other fields, as above
    temporal_activities=_temporal_activities,
    database_migrations="example_plugin.migrations",
)
```

```python
# example_plugin/migrations/0001_targets.py
import sqlalchemy as sa
from alembic import op

revision = "0001_targets"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "plugin_example__targets",
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
    )
```

Use the tables from an activity that Seizu's Temporal worker runs:

```python
# example_plugin/activities.py
import sqlalchemy as sa
from reporting.workflow_plugins import database_transaction
from temporalio import activity


@activity.defn(name="example_forget_target")
async def forget_target(name: str) -> None:
    async with database_transaction() as connection:
        await connection.execute(sa.text("DELETE FROM plugin_example__targets WHERE name = :name"), {"name": name})
```

- **Name every table `plugin_<name>__…`,** with the plugin's `name`. That name must then be
  lowercase words joined by single underscores, of at most 32 characters. The Temporal
  worker refuses to start if a migration creates, drops or replaces any other table in the
  schema Seizu uses. It does not notice other changes to one, or tables in other schemas, so
  don't touch either.
- **The Temporal worker applies new revisions when it starts,** in one transaction, before it
  runs any activity. If one fails, nothing changes and the worker stops with an error naming
  the plugin. Operations that can't run in a transaction, such as
  `CREATE INDEX CONCURRENTLY`, don't work.
- **Only add to the schema.** During an upgrade, workers with the previous version still use
  the tables. A worker with an older version can't start once a newer one has migrated.
- **Never edit or remove a released revision,** and keep a single head.
- **Call activities by name from workflow code.** Their module imports
  `reporting.workflow_plugins`, which Temporal's workflow sandbox must not load.
- **Keep transactions short,** without other I/O inside: connections come from the pool that
  the rest of the worker uses. One statement may take up to `SQL_STATEMENT_TIMEOUT`.
- **Use only your own tables.** Seizu's are internal, and change without notice.
- **Delete what you no longer need.** Nothing else does.
- **SQLAlchemy 2 and Alembic come with Seizu.** Use them as development dependencies.

## Offering data to graph sync

[Graph sync](../install/graph-sync.md) can copy a plugin's records into the graph, next to
cartography's data. Declare a dataset for each kind of record:

```python
from collections.abc import Mapping, Sequence
from typing import Any

from reporting.workflow_plugins import GraphSyncDataset, GraphSyncLink


async def _read_targets(keys: Sequence[str] | None) -> Sequence[Mapping[str, Any]]:
    from example_plugin.activities import read_targets

    return await read_targets(keys)


TARGETS = GraphSyncDataset(
    name="targets",
    title="Example targets",
    description="The targets that were synchronized, linked to their repositories.",
    label="SeizuExampleTarget",
    key="name",
    properties=("name", "synced_at", "repository_url"),
    synced=("Target name, repository URL, and when it was last synchronized", "Links to its CodeRepository"),
    never_synced=("Targets' settings",),
    read=_read_targets,
    links=(GraphSyncLink("SEIZU_EXAMPLE_TARGETS", "repository_url", "CodeRepository", "_ont_url"),),
)

PLUGIN = WorkflowPlugin(
    name="example",
    # ... the other fields, as above
    graph_sync_datasets=[TARGETS],
)
```

Queue each change, including a deletion, in the transaction that makes it:

```python
from reporting.workflow_plugins import database_transaction, enqueue_graph_sync

async with database_transaction() as connection:
    await connection.execute(sa.text("DELETE FROM plugin_example__targets WHERE name = :name"), {"name": name})
    await enqueue_graph_sync(connection, "example", "targets", [name])
```

- **Nothing is copied until an admin enables the dataset.** They decide by `synced` and
  `never_synced`, so state exactly what is copied. Everyone who can query the graph can read it:
  leave out secrets, internal locations, and who did what.
- **`read` returns current records:** those with the given keys, or all of them for `None`. Seizu
  deletes the node of a record that it leaves out. It runs only in the Temporal worker,
  must not block the event loop, and is stopped after two minutes.
- **A new property needs no new consent.** Where the dataset is already enabled, it reaches the graph
  when the plugin is upgraded. Add only what is no more sensitive than the rest, update `synced`, and
  name it in the release notes. Offer anything else as a new dataset, which starts disabled.
- **Only `properties` are copied.** Values are strings, numbers, booleans, `None` or lists of
  strings. Write times as ISO 8601 strings. The key is a string that is not empty, and no property is named `id`.
- **The label** is `Seizu`, the plugin's name in CamelCase, and what the record is. Relationship
  types start with `SEIZU_`.
- **Links only go to cartography's ontology,** by a property that starts with `_ont_`. Seizu keeps
  them up to date. Links to `CVE` are not supported.
- **A missed change is repaired** by the next full check, every hour by default.
- **Never rename** a dataset, label, key or relationship once released: nothing removes the old
  nodes.
- **Document the label, relationship types and ontology properties,** which operators with a
  [restricted graph user](../install/graph-sync.md#a-dedicated-user-for-graph-sync-recommended-on-enterprise)
  must grant.

A plugin that uses this needs a Seizu that has it. An older one does not start.
