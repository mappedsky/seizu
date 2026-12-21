# Scheduled Cartography Syncs

## Purpose

Seizu reports over graph data loaded by [cartography](https://github.com/cartography-cncf/cartography). Running cartography by hand (`make sync_*`) works for development. For production, the `cartography_sync` activity runs it on a schedule: a [workflow](workflows.html) holds an ordered list of cartography module runs, and a dedicated container executes them.

## Architecture

```
workflow ── cartography_sync activity ──> Temporal server
                                              │
                                              ▼
                                    seizu-temporal-worker
                              (seizu-cartography-worker-plugin:
                                 orchestration, no credentials)
                                              │ task queue: seizu-cartography
                                              ▼
                                   seizu-cartography-worker
                              (cartography, its credentials, and
                                  the list of what may be run)
```

| Part | Comes from | Version |
|---|---|---|
| The activity and its workflows | [seizu-cartography-worker-plugin](https://github.com/mappedsky/seizu-cartography-worker-plugin), a [workflow plugin](../dev/workflow-plugins.html) | Included in Seizu's image and package |
| Cartography and the worker | [seizu-cartography-worker](https://github.com/mappedsky/seizu-cartography-worker), published as `ghcr.io/mappedsky/seizu-cartography-worker` | Yours to choose; independent of Seizu's |

The worker tells Seizu which modules and options it supports, and the workflow editor offers those. To move to another cartography release, run another worker image; Seizu does not change.

## Setting it up

1. Run the worker next to Seizu's Temporal worker. It needs `TEMPORAL_ADDRESS`, `CARTOGRAPHY_NEO4J_URI`, and the credentials of the modules you want. [Its README](https://github.com/mappedsky/seizu-cartography-worker#readme) lists every variable, module and file.
2. If you change `CARTOGRAPHY_TASK_QUEUE` or `TEMPORAL_NAMESPACE`, set the same value on Seizu's web service, Seizu's Temporal worker and the cartography worker.
3. Leave `TEMPORAL_ENABLED_WORKFLOWS` empty, or include `cartography_sync`.

To limit what schedules may run, set `CARTOGRAPHY_ENABLED_MODULES` on the cartography worker.

## Configuring a scheduled sync

1. Create a workflow with a time or watch trigger. No query is needed.
2. Add a `cartography_sync` activity with no input. Its fields:
   - **Intel modules**: an ordered list of module runs, executed one at a time. Each run picks a module and shows that module's options.
   - **Stop on failure**: skip the remaining runs when one fails. Off by default: the failure is recorded and the list continues.
   - **Per-module timeout (minutes)**: a run past it is stopped and marked failed.
3. Save. Modules and options the worker does not offer are rejected, with the reason.

Order matters, and nothing is added for you:

- Put `create-indexes` first and `analysis` last.
- Put modules that enrich others after them: `cve_metadata` follows the modules that create CVEs.

For parallel syncs, put several cartography activities in one workflow stage. Two runs of the same module never overlap, whichever workflow or schedule they belong to, because concurrent runs would delete each other's data. The second waits up to `CARTOGRAPHY_MODULE_WAIT_SECONDS`, then is recorded as failed.

Cartography updates `SyncMetadata` when a module finishes, so a workflow with a **watch scan** on that module runs after each sync.

## Settings

On Seizu's **web service** and **Temporal worker**:

| Setting | Default | What it controls |
|---|---|---|
| `CARTOGRAPHY_TASK_QUEUE` | `seizu-cartography` | The task queue the cartography worker polls |
| `CARTOGRAPHY_MODULE_TIMEOUT_SECONDS` | `3600` | Default limit for one module run |
| `CARTOGRAPHY_MODULE_WAIT_SECONDS` | `3600` | How long a run waits for an overlapping run of the same module |
| `CARTOGRAPHY_SYNC_RETRY_ATTEMPTS` | `2` | Attempts per module run; configuration errors never retry |

The worker's own settings are in [its README](https://github.com/mappedsky/seizu-cartography-worker#configuration).

## Security model

- **Credentials stay in the cartography worker.** Seizu never receives them, and the worker receives none of Seizu's.
- **The worker decides what runs.** It checks every run against its own list of modules and options, whatever Seizu checked before, and builds the command itself without a shell. No option can name an environment variable, a file or the graph database.
- **Permissions:** creating and editing workflows needs `scheduled_queries:write`.

## Troubleshooting

The form says why when it has no modules to offer:

| Message | What to do |
|---|---|
| No cartography worker is polling task queue … | Start the worker, and check that `CARTOGRAPHY_TASK_QUEUE`, `TEMPORAL_ADDRESS` and `TEMPORAL_NAMESPACE` match on both sides |
| The worker … does not support `seizu-cartography/1` | Replace the former `ghcr.io/mappedsky/seizu-cartography` image with `ghcr.io/mappedsky/seizu-cartography-worker` |

A new worker is noticed within a few minutes; reload the page to see its modules. Saved syncs run whether or not the form can be filled.

For a failed run, see the workflow's **Workflow runs** panel, the Temporal Web UI, or the worker's log, which has cartography's output.

## Local development

`make up` starts the published worker image as `seizu-cartography-worker`. Set the variables of the modules you want in `.env`; the `cve` module needs none and is the easiest to try. `docker compose logs -f seizu-cartography-worker` shows cartography's output.

To try another release, or a local build of the worker's repository, set `CARTOGRAPHY_WORKER_IMAGE` in `.env`.

The one-off `cartography` compose service (`make sync_*`) is for manual runs and has its own cartography version.
