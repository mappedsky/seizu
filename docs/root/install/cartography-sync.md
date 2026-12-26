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
                              (cartography and its credentials;
                                 checks every run, then runs it)
```

| Part | Comes from | Version |
|---|---|---|
| The activity and its workflows | [seizu-cartography-worker-plugin](https://github.com/mappedsky/seizu-cartography-worker-plugin), a [workflow plugin](../dev/workflow-plugins.html) | Included in Seizu's image and package; can be upgraded |
| Cartography and the worker | [seizu-cartography-worker](https://github.com/mappedsky/seizu-cartography-worker), published as `ghcr.io/mappedsky/seizu-cartography-worker` | Yours to choose |

Both are versioned by the cartography release they are for, such as `0.146.0`, with a fourth number for later fixes to the same release. Each Seizu release includes a plugin, and its `docker-compose.yml` names the matching worker.

**Upgrade the worker first, then Seizu.** Check that the worker accepts the workflow plugin version in Seizu.
The worker accepts its installed version and other versions listed as compatible. A version mismatch fails
the sync with an error that names the versions. [Cartography worker compatibility](https://github.com/mappedsky/seizu-cartography-worker#versions)

## Setting it up

1. Run the worker next to Seizu's Temporal worker. It needs `TEMPORAL_ADDRESS`, `CARTOGRAPHY_NEO4J_URI`, the credentials of the modules you want, and the address of any service that isn't at its usual one, such as `CARTOGRAPHY_GITLAB_URL`. [Its README](https://github.com/mappedsky/seizu-cartography-worker#readme) lists every variable, module and file.
2. If you change `CARTOGRAPHY_TASK_QUEUE` or `TEMPORAL_NAMESPACE`, set the same value on Seizu's Temporal worker and the cartography worker.
3. Leave `TEMPORAL_ENABLED_WORKFLOWS` empty, or include `cartography_sync`.

To limit what syncs may run, set `CARTOGRAPHY_ENABLED_MODULES` on Seizu's web service and Temporal worker, and on the cartography worker. In Seizu it limits what can be chosen and saved; the cartography worker enforces it.

### Configuring the OCI registry allowlist

With the Cartography workflow plugin `0.146.0.2` or a compatible release and a Cartography worker that
supports the worker allowlist, `oci_registry` takes its registry hosts and repositories from a query. Include
`oci_registry` in any configured module allowlist. When using Helm, define the registries under
`cartographyWorker.ociRegistries`. With Docker Compose, set `CARTOGRAPHY_OCI_REGISTRIES` in `.env`.
The worker uses the configured URL for an approved host. Set a profile's `query_host` if the hostname
in the query differs from the URL host.
[Cartography worker configuration](https://github.com/mappedsky/seizu-cartography-worker#oci-registry-allowlist)

Connect the query to a Cartography activity with an `oci_registry` run and run it before importing Trivy findings.
The worker runs one Cartography command per approved host. It warns about skipped hosts and reports an OCI
failure if the allowlist is empty or none of the query's hosts are approved.

**Upgrade change in workflow plugin 0.146.0.2.** OCI inventory requires explicit repository lists from a query.
Replace manually configured OCI runs and connect the query. This also replaces the former full-catalog behavior
when the repository list was omitted.

For a registry that requires authentication, set `authenticated: true` in its profile and give the worker
its username and password through environment variables. For ID `ghcr`, use
`CARTOGRAPHY_OCI_REGISTRY_GHCR_USERNAME` and `CARTOGRAPHY_OCI_REGISTRY_GHCR_PASSWORD`. In Helm, put those
keys in the Cartography worker Secret. With Docker Compose, put them in `../seizu-cartography-worker.env`,
relative to `docker-compose.yml`. Set `SEIZU_CARTOGRAPHY_WORKER_ENV_FILE` to use another path outside all
Compose bind mounts. For legacy single-registry authentication, supply `CARTOGRAPHY_OCI_REGISTRY_USERNAME`
and `CARTOGRAPHY_OCI_REGISTRY_PASSWORD` in the Helm worker Secret or as environment variables when running Compose.
Compose also reads the legacy variables from the project's `.env`. Replace existing OCI runs that supply a username.

### Finding repositories with a graph query

Use a Kubernetes inventory activity before the query on a new graph. The query reads Kubernetes image
references that are already in the graph. Run OCI inventory in a later activity that consumes its output.
Run Kubernetes again after OCI inventory to link containers to newly imported images. For recurring
workflows, the next Kubernetes sync can create those links.

```cypher
MATCH (container:KubernetesContainer)
WHERE container.image IS NOT NULL AND container.image <> ''
  AND NOT container.image =~ '(?i)^sha256:[0-9a-f]{64}$'
WITH split(container.image, '@')[0] AS image
WITH image, split(image, '/')[0] AS first
WITH image, first, image CONTAINS '/' AND (first CONTAINS '.' OR first CONTAINS ':' OR first = 'localhost')
  AS has_registry
WITH CASE WHEN has_registry THEN first ELSE 'docker.io' END AS host,
  CASE WHEN has_registry THEN substring(image, size(first) + 1) ELSE image END AS repository_tag
WITH CASE WHEN host IN ['docker.io', 'index.docker.io', 'registry-1.docker.io'] THEN 'docker.io' ELSE host END
  AS registry, split(repository_tag, ':')[0] AS path
WITH registry, CASE WHEN registry = 'docker.io' AND NOT path CONTAINS '/' THEN 'library/' + path ELSE path END
  AS repository
WITH registry, collect(DISTINCT repository) AS repositories
RETURN {registry: registry, repositories: repositories} AS details
```

The query must return one `details` map per host, with the registry hostname and the complete `repositories`
list to track there. Cartography treats it as the registry inventory and removes stale graph data for
repositories omitted from a successful host sync. Empty or ambiguous lists for approved hosts fail before inventory
starts. The current Cartography release inventories all tags in each repository. Large public repositories can
exceed a registry's rate limit, especially with anonymous Docker Hub access. Use credentials limited to repository
content that can be shared in the graph.

On Cartography 0.146.0, an unreadable repository can fail the host sync before cleanup. This includes private
repositories the worker cannot read and nonexistent names from pod specs. Use a trusted source for the inventory
query or constrain pod-derived results to repositories the worker should be able to read.

Cleanup only visits hosts that are synced. If a host disappears from the query or is removed from the worker
allowlist, its previously imported inventory stays in the graph until it is retired separately.

## Using another cartography release

Newer than the one your Seizu release includes, for example:

1. Run `ghcr.io/mappedsky/seizu-cartography-worker` with the tag of that release. If it lists your plugin version as compatible, you can stop here: syncs use the new cartography with the options your plugin knows.
2. For the new release's modules and options, build an image with its plugin version, and use it for Seizu's web service and Temporal worker:

   ```dockerfile
   FROM ghcr.io/mappedsky/seizu:<version>
   USER root
   RUN uv pip install --system seizu-cartography-worker-plugin==<version>
   USER seizu
   ```

## Configuring a scheduled sync

1. Create a workflow with a time or watch trigger. For OCI inventory, include a prior query activity that returns registry hosts and repositories.
2. Add a `cartography_sync` activity. Connect the query output for OCI inventory. Other modules can run without input. Its fields:
   - **Intel modules**: an ordered list of module runs, executed one at a time. Each run picks a module and shows that module's options.
   - **Stop on failure** skips the remaining Cartography stages when a stage fails. It is off by default.
     OCI configuration errors, including missing or invalid query results, are reported with the affected OCI run.
     If the preceding query activity itself fails, the workflow stops before the Cartography activity starts.
   - **Per-module timeout (minutes)**: a run past it is stopped and marked failed.
3. Save. Modules that are not enabled, and invalid options, are rejected with the reason.

Order matters, and nothing is added for you:

- Put `create-indexes` first and `analysis` last.
- Put modules that enrich others after them: `cve_metadata` follows the modules that create CVEs.

For parallel syncs, put several cartography activities in one workflow stage. Two runs of the same module never overlap, whichever workflow or schedule they belong to, because concurrent runs would delete each other's data. The second waits up to `CARTOGRAPHY_MODULE_WAIT_SECONDS`, then is recorded as failed.

Cartography updates `SyncMetadata` when a module finishes, so a workflow with a **watch scan** on that module runs after each sync.

## Settings

On Seizu's **web service** and **Temporal worker**:

| Setting | Default | What it controls |
|---|---|---|
| `CARTOGRAPHY_ENABLED_MODULES` | all | Comma-separated modules a workflow may use |
| `CARTOGRAPHY_TASK_QUEUE` | `seizu-cartography` | The task queue the cartography worker polls |
| `CARTOGRAPHY_MODULE_TIMEOUT_SECONDS` | `3600` | Default limit for one module run |
| `CARTOGRAPHY_MODULE_WAIT_SECONDS` | `3600` | How long a run waits for an overlapping run of the same module |
| `CARTOGRAPHY_QUEUE_WAIT_SECONDS` | `600` | How long a module run waits for a cartography worker to pick it up, on each attempt. The sync then fails |
| `CARTOGRAPHY_SYNC_RETRY_ATTEMPTS` | `2` | Attempts per module run; configuration errors never retry |

The worker's own settings are in [its README](https://github.com/mappedsky/seizu-cartography-worker#configuration).

## Security model

- **Credentials stay in the cartography worker.** Seizu never receives them, and the worker receives none of Seizu's.
- **The worker decides what runs.** It checks every run against its own copy of the module list, whatever Seizu checked before, and builds the command itself without a shell. No option can name an environment variable, a file or the graph database.
- **Workflow authors can't choose where credentials go.** The address a module connects to is a setting of the cartography worker, not an option of the workflow.
- **Permissions:** creating and editing workflows needs `scheduled_queries:write`.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `no cartography worker picked up module` | A cartography worker is running, and `CARTOGRAPHY_TASK_QUEUE`, `TEMPORAL_ADDRESS` and `TEMPORAL_NAMESPACE` match on both sides. If it only restarts slowly, raise `CARTOGRAPHY_QUEUE_WAIT_SECONDS` |
| `not run: Seizu has seizu-cartography-worker-plugin …` | Use a worker that lists the workflow plugin version as compatible |
| `is a setting of the cartography worker, not a param` | Set the named variable on the cartography worker, then remove the module run from the workflow and add it again |
| `is not in this worker's CARTOGRAPHY_ENABLED_MODULES allowlist` | The setting differs between Seizu and the cartography worker |
| `requires env vars not set on the sync worker` | The module's credentials and address on the cartography worker |

For a failed run, see the workflow's **Workflow runs** panel, the Temporal Web UI, or the worker's log, which has cartography's output.

## Local development

`make up` starts the published worker image as `seizu-cartography-worker`. Set the variables of the modules you want in `.env`; the `cve` module needs none and is the easiest to try. `docker compose logs -f seizu-cartography-worker` shows cartography's output.

To try another release, or a local build of the worker's repository, set `CARTOGRAPHY_WORKER_IMAGE` in `.env`.

The one-off `cartography` compose service (`make sync_*`) is for manual runs.
