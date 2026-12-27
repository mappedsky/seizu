# Upgrading Seizu

Read the [changelog](https://github.com/mappedsky/seizu/blob/master/CHANGELOG.md)
from the version you run through the version you plan to deploy. Breaking
changes link to the applicable procedure in this guide. Do not skip intermediate
procedures when upgrading across more than one release.

For every production upgrade:

1. Record the running Seizu version and take recoverable backups of PostgreSQL,
   the chat checkpoint database, configuration files, and deployment secrets.
2. Read every applicable breaking-change section and identify settings that
   must be added, removed, or renamed before startup.
3. Quiesce writes and stop the web and Temporal worker processes when a
   procedure calls for an offline migration. A database backup taken while
   writes continue is not a cutover point.
4. Apply the release-specific procedure below. Seizu runs inspector-guarded
   Alembic application-schema migrations during startup; LangGraph owns the
   checkpoint schema. A release-specific data migration is never implied by
   those schema upgrades.
5. Verify schema versions, entity counts, schedules, authentication, and a
   representative report before reopening traffic.
6. Keep the pre-upgrade backups and old deployment artifacts until the
   verification window closes. Do not run an older Seizu release against a
   database written by a newer one unless its upgrade procedure explicitly says
   that downgrade is supported.

## 8.0.0

`oci_registry` syncs take their repositories from a query, and need an allowlist on the cartography worker. There
are no database migrations.

Before you upgrade, check whether you:

- run cartography syncs: upgrade the cartography worker to
  `ghcr.io/mappedsky/seizu-cartography-worker:0.146.0.4` before you upgrade Seizu. Older workers refuse syncs
  from this release;
- sync `oci_registry`: list the registries in `CARTOGRAPHY_OCI_REGISTRIES` on the cartography worker, and
  replace runs configured by hand with ones that take their repositories from a query.
  [Configure the allowlist](cartography-sync.md#configuring-the-oci-registry-allowlist);
- parse the logs of the cartography or Trivy worker: cartography worker `0.146.0.4` and Trivy worker `0.77.0.4`
  write them as JSON.

## 7.0.0

Skillsets are removed; [Agent Plugins](agent-plugins.md) hold every skill. One data-only migration (`0023`)
applies at startup.

Before you upgrade, check whether you:

- run a release that predates Agent Plugins: upgrade to 6.1.0 and start it once first. It turns each skillset
  into a plugin, and this release does not;
- edited skills as skillsets, on their pages, through the API or by asking chat:
  [check that the edits reached the plugins](#skillset-edits-that-never-reached-a-plugin);
- have the seeded `skill_authoring` plugin, or a skill that uses a `skillsets__*` tool:
  [update it](#skills-that-use-the-skillsets-tools);
- have `skillsets` in a seed file, in `MCP_ENABLED_BUILTINS`, in a script or in a role:
  [move them to plugins](#moving-from-skillsets-to-plugins);
- enabled graph sync's Image scans dataset: [more is copied into the graph](#what-graph-sync-copies-after-this-upgrade);
- scan images with Trivy: also upgrade the Trivy worker to `0.77.0.2`, for
  [multi-platform images](trivy-image-scan.md#multi-platform-images). It then asks registries which image
  each tag stands for at every run. The older worker keeps working as before;
- have workflows whose queries return more rows than their limits: their runs now end as completed with errors
  instead of completed. This includes limits you set on purpose, as saved limits do not show whether they were
  chosen. [Raise the limits, put `LIMIT` in the query, or select **Drop extra rows without an error**](workflows.md#rows-over-the-limits).

### What graph sync copies after this upgrade

A dataset that is already enabled starts to copy these without asking again. To prevent it, disable the
dataset before you upgrade. That removes its nodes.

| Dataset | Added |
|---|---|
| Image scans | `reason`: why the last attempt to scan an image failed or was refused, as one of [these codes](trivy-image-scan.md#why-an-image-was-not-scanned). The error message is not copied |
| Image scans | `requested_platform`: the platform the last attempt asked for, such as `linux/arm64` |
| Image scans | Failed and refused images that the workflow named by tag, if their digest is known. Until now, only those named by digest were copied |

The other datasets copy what they did in 6.1.0.

### Skillset edits that never reached a plugin

If a package had been published over a skillset's plugin, a later edit to the skillset was saved and shown
there, but the plugin kept its old text, and chat used the plugin. This release no longer shows
the skillset text.

Before you upgrade, compare each skillset's page with its plugin. Copy the text you want to keep into the
plugin editor and publish it.

If you have already upgraded, nothing is lost: the migration leaves the old tables in place and logs a warning
naming each skillset that differs from its plugin, and the skills that differ. Either side may be the newer one:
a plugin edited or installed after the skillset is reported too, and needs nothing. Read the skillset's text with:

```sql
SELECT skill_id, name, updated_at, template FROM skills WHERE skillset_id = '<id>';
```

Seizu no longer reads `skillsets`, `skillset_versions`, `skills` or `skill_versions`. Drop them once you need
nothing from them.

### Skills that use the skillsets tools

Installed skills are not rewritten: the arguments changed along with the names, so a new name alone would not
make their instructions right. What happens depends on where a skill names the old tool:

- in `allowed-tools`: the skill disappears from chat and MCP until you change it;
- only in its instructions: the skill still runs, but that step fails.

The migration logs a warning naming each skill of either kind. It does not look inside a skill's
`references/` or `scripts/`.

The seeded `skill_authoring` plugin is now `plugin_authoring`. Run `seizu seed`, or install
`.config/dev/seizu/plugins/plugin-authoring`, then delete `skill_authoring`, whose skills stay hidden. Copy
anything you changed in it first. A workflow, or a scheduled chat's prompt, that names `skill_authoring__…` needs the new name:
`plugin_authoring__authoring_workflow` or `plugin_authoring__inventory_review`. To find the rest from chat,
ask it to review your plugins for missing tools.

In your own skills, use these names:

| Removed | Use |
|---------|-----|
| `skillsets__list`, `get`, `update`, `delete`, `list_versions` | `plugins__` and the same name |
| `skillsets__create` | `plugins__create`, which takes a package `name` such as `cloud-review` |
| `skillsets__list_skills`, `get_skill`, `create_skill`, `update_skill`, `delete_skill`, `render_skill` | `plugins__` and the same name |
| `skillsets__list_skill_versions`, `get_version`, `get_skill_version` | `plugins__list_versions`, then `plugins__get_skill` with a `revision` |

The arguments change too: `skillset_id` is `plugin_id`, a skill's `name` is `title`, and `tools_required` is
`allowed_tools`. To turn a skill or plugin on or off, use `plugins__set_skill_enabled` or `plugins__set_enabled`.

### Moving from skillsets to plugins

- **Seed files.** A file with skills under `skillsets` is refused. Package them, and list the package under
  `plugins`. An empty `skillsets` is ignored.
- **`MCP_ENABLED_BUILTINS`.** Replace `skillsets` with `plugins`. The old name is ignored, so without the change
  the tools are missing. The `plugins` group does more than `skillsets` did: `plugins__install` publishes a whole
  ZIP package, which can carry scripts and external MCP server declarations, to anyone with `plugins:write`, and
  `plugins__delete` removes a package with all its revisions for anyone with `plugins:delete`. Review who holds
  those permissions before you add it. The group is on by default if you don't set this variable.
- **API and CLI.** `/api/v1/skillsets` and `seizu skillsets` are gone. Use `/api/v1/plugins` and `seizu plugins`.
- **Roles.** `skillsets:*`, `skills:read`, `skills:write` and `skills:delete` are gone. A role that held both
  `skillsets:write` and `skills:write` now holds `plugins:write`, and the same for read and delete. A role
  that held only one of a pair loses it, so review those. `skills:render` is unchanged, except that `plugins__render_skill` also
  needs `plugins:read`, because it shows skills that are turned off.
- **Workflow activities that run a skill** now fail if the skill is missing, instead of running without it. A
  scheduled chat only names skills in its prompt, so check those prompts yourself.

## 6.1.0

No setting is required, and Seizu's own schema does not change. At startup, the Temporal worker creates
the tables of the bundled Trivy plugin, in the application database and with Seizu's own database user.

Before you upgrade, check whether you:

- run cartography syncs: replace the worker image with
  `ghcr.io/mappedsky/seizu-cartography-worker:0.146.0.1` before you upgrade Seizu. The 0.146.0 worker
  refuses syncs from Seizu 6.1.0, and the new one also accepts them from 6.0.0;
- want to scan container images: run the new worker, as in
  [Container Image Scans](trivy-image-scan.md). Without it, nothing changes;
- want the new Image scans dataset, and graph sync has its own Neo4j user or creates no schema itself:
  add the [new grants](graph-sync.md#a-dedicated-user-for-graph-sync-recommended-on-enterprise) and
  run the schema command again before enabling it;
- use this repository's `docker-compose.yml` and put your own Trivy reports in
  `.compose/cartography/reports/trivy`: the cartography worker now reads the `trivy_reports` volume
  instead, so copy them there.

## 6.0.0

Seven additive schema migrations (`0016` to `0022`) apply at startup. The first start also indexes the
text of existing reports for search, and the other search indexes fill in the background after it,
without blocking writes. No setting is required unless a section below applies to you.

Before you upgrade, check whether you:

- run cartography syncs: [replace the worker image](#the-cartography-worker-is-a-separate-image);
- have your own queries that match `CVE` nodes:
  [update them](#cartography-changes-how-cves-are-stored);
- run CVE remediation on E2B cloud: [build its templates](#e2b-templates-for-cve-remediation);
- run CVE remediation anywhere:
  [Seizu now acts on open pull requests](#cve-remediation-follows-up-its-pull-requests);
- read `POST /api/v1/query` results in your own code:
  [ids are now strings](#query-results-identify-nodes-by-element-id).

### The cartography worker is a separate image

Applies if you run `cartography_sync` activities. `ghcr.io/mappedsky/seizu-cartography` is no longer
published. Its replacement, `ghcr.io/mappedsky/seizu-cartography-worker`, is built in
[its own repository](https://github.com/mappedsky/seizu-cartography-worker) and versioned by
cartography release. Your settings, credentials and mounts stay as they are, and so do saved workflows,
except for service addresses you changed (step 4).

1. Replace the image with `ghcr.io/mappedsky/seizu-cartography-worker:0.146.0`. In the Helm chart, set
   `cartographyWorker.image.repository` and `cartographyWorker.image.tag`.
2. Remove any `command` or `args` naming `cartography_sync.worker`: the image's default command is new.
3. If you built the image from Seizu's repository (`Dockerfile.cartography`,
   `make build_cartography_worker`), build it from the worker's repository instead.

4. Move custom service addresses to the worker. A module's address, such as a self-hosted GitLab's URL
   or the Wiz API endpoint, is no longer an option of the workflow, because cartography sends the
   module's credentials to it. For each workflow that sets one:

   - Set the variable on the worker: the old option's name in capitals after `CARTOGRAPHY_`, so
     `gitlab_url` becomes `CARTOGRAPHY_GITLAB_URL`. The
     [module list](https://github.com/mappedsky/seizu-cartography-worker-plugin/blob/main/docs/modules.md)
     has them all, and says which modules need one.
   - In the workflow, remove that module's run and add it again without the address.

   Until then the sync fails with an error naming the variable. An address left at its default needs
   nothing. The worker has one address for each module, as it has one
   credential.

Upgrade Seizu and the worker in the same deployment. The new worker refuses runs from the former Seizu.
The former worker doesn't check versions and would keep running syncs from the new one, so don't leave
it in place. For later upgrades, [upgrade the worker first](cartography-sync.md).

### Cartography changes how CVEs are stored

Applies to every graph cartography fills, from cartography 0.146.0. Cartography migrates the graph as each module next syncs.

- **A `CVE` node is now shared by the findings that report it.** `CVE` is still the label to query for a
  vulnerability from any source, but each Dependabot, Semgrep, SentinelOne, Wiz, Orca or Inspector finding
  used to be a `CVE` node of its own. Those sources now have one `CVE` node for each vulnerability, and
  their findings point to it with `HAS_VULNERABILITY`. The repository and the state stay on the finding.
  Seizu's own reports and workflows are not affected. In your own reports, tools and workflows, change
  queries that match `CVE` to reach a repository or a finding's fields:

  ```cypher
  // Before
  MATCH (c:CVE)-[:FOUND_IN]->(repo:CodeRepository)
  WHERE c.state = 'open'
  RETURN repo._ont_fullname, c._ont_cve_id
  // After
  MATCH (c:CVE)<-[:HAS_VULNERABILITY]-(finding)-[:FOUND_IN]->(repo:CodeRepository)
  WHERE finding.state = 'open'
  RETURN repo._ont_fullname, c._ont_cve_id
  ```

- **BigFix now checks the server's certificate.** For a private CA, mount its PEM file in the cartography
  worker and set `CARTOGRAPHY_BIGFIX_CA_BUNDLE` to its path.
- **JumpCloud now uses `jumpcloud_org_id` to choose the organization**, so it must be the real ID.

Cartography's [release notes](https://github.com/cartography-cncf/cartography/releases/tag/0.146.0) list
the other changes.

### Query results identify nodes by element id

Applies if anything outside Seizu's own UI reads `POST /api/v1/query` results. A node's or
relationship's `id`, and a relationship's `start_node_id` and `end_node_id`, are now the graph's
element id strings (`4:<database uuid>:12` on Neo4j) rather than integers. Use them as opaque
strings: Cypher's `elementId(n) = $id` finds the node again.

### `GRAPH_DB_ENGINE`

Nothing to do on Neo4j: `GRAPH_DB_ENGINE` defaults to `neo4j`. To run on ArcadeDB, see
[graph engines](graph-engines.md). Seizu now checks at startup that the graph server is the engine
configured, and refuses to query one that is not.

### The MCP graph query rejects large cartesian products on Neo4j

Applies if `MCP_GRAPH_QUERY_REJECT_UNINDEXED=true` (the default). Neo4j reports a cartesian product
below the notification severity Seizu asks for, so `graph__query` ran every such query. Seizu now
reads them from the plan, and by default `graph__query` returns the plan instead of running one
whose non-index scans multiply past `MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS`; joining index
lookups is still allowed. Set `MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS=reject` to refuse every cartesian
product, or `allow` to keep running them all. Report panels and the query console are unaffected.
Validation also now warns on Neo4j when a query uses a `$parameter` that was not given.

### E2B templates for CVE remediation

Applies if you run CVE remediation on E2B cloud. A run is refused until this is
done; nothing else in Seizu is affected.

1. Build the agent template, and the proxy template if
   `SANDBOX_AGENT_CREDENTIAL_PROXY_ENABLED=true`, into the E2B team of your
   `SANDBOX_API_KEY`, as
   [the CVE remediation guide](cve-remediation.md#the-agent-template) shows.
2. On the Temporal worker, set `SANDBOX_AGENT_E2B_TEMPLATE` (and
   `SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE`) to the `<name>:<build id>`
   the builder printed.
3. Remove `SANDBOX_AGENT_TEMPLATE`, `SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE`
   and `SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS_FILE`. A run is refused
   while any of them is set, with a message naming its replacement.
4. Run `make remediation_smoke SMOKE_REPO=org/repo`, and
   `make remediation_smoke SMOKE_PROXY=1` if you use the proxy.

A self-hosted E2B backend (`SANDBOX_DOMAIN`) ignores templates and needs none:
the run installs `gh` and the agent CLI as before. The credential proxy no
longer runs there, because nothing installs LiteLLM at run time. Use
`SANDBOX_AGENT_API_KEY_COMMAND` for short-lived keys instead.

### CVE remediation follows up its pull requests

Applies if the Temporal worker has `REMEDIATION_GITHUB_TOKEN`. Seizu now revisits its open remediation
pull requests on its own, every hour and whenever their base branch moves. It resolves conflicts and
failing CI with the coding agent, rebases a branch that must be up to date to merge, and closes a pull
request whose vulnerability is gone. It only acts on pull requests that its own GitHub account opened.
One opened before the upgrade is included once a run next reaches its dependency.

To keep the former behavior, set `REMEDIATION_RECONCILE_INTERVAL_SECONDS=0`. See
[the pull request lifecycle](cve-remediation.md#pull-request-lifecycle) for what it does and its limits.

### User-visible behavior changes to announce

- The query console offers to write queries from a question to everyone with `query:execute` and
  `chat:use`, where chat is enabled. Each question is a model call. Set
  `QUERY_GENERATION_ENABLED=false` to turn it off.
- The top bar has a search box, which finds only what each user can already open.

## 5.7.0

One additive schema migration (`0015`) and no new or removed settings.

### Sub-spaces gain a display position

Migration `0015_subspace_position` adds a `position` column to `subspaces`
(`NOT NULL DEFAULT 0`) at startup, inspector-guarded like every revision.

1. No action is needed. Every existing sub-space starts at `0`, so lists fall
   back to creation order — what those spaces showed before.
2. Reordering needs `spaces:write`, through the contents page,
   `PUT /api/v1/spaces/{id}/subspace-order` or `spaces__reorder_subspaces`.
3. Re-seeding orders an existing space's sub-spaces as the YAML lists them;
   sub-spaces the YAML does not declare stay, after the declared ones.

### User-visible behavior changes to announce

1. **Chat:** Enter sends and Shift, Ctrl or Cmd+Enter adds a line. Bypass
   confirmations lives in the Confirmations panel, asks for acknowledgement the
   first time it is turned on in a visit, and turns off when the user leaves the
   page.
2. **Query console:** Enter adds a line; Ctrl or Cmd+Enter runs.
3. **Report panels:** pie and bar panels whose categories are all severity
   levels use fixed severity colors, ordered Critical to Info. Threshold colors
   may use palette names (`flare`, `ember`, `aurora`, …); existing CSS colors are
   unchanged.

### Building from source: a one-week release cooldown

`pyproject.toml` (`exclude-newer`), `bunfig.toml` (`minimumReleaseAge`) and
`docs/build.sh` resolve only package versions published at least seven days ago.
A pinned image build from the shipped lockfiles is unaffected. If you relock or
add a dependency and need a newer release, exempt that one package with
`exclude-newer-package` or `minimumReleaseAgeExcludes` rather than shortening
the window.

## 5.6.0

No schema migrations, no new settings and nothing removed. Three new
dependencies, so this release is a rebuild rather than a restart:
`asgi-correlation-id`, `uvicorn-worker` and
`opentelemetry-instrumentation-fastapi`.

### The gunicorn worker class moved

Seizu now runs under `uvicorn_worker.UvicornWorker`, from the `uvicorn-worker`
distribution upstream points at; the in-tree `uvicorn.workers` module is
deprecated and warns on import. The shipped `Dockerfile` and
`scripts/dev_entrypoint.sh` are updated.

1. Update any deployment that names the worker class itself — a Helm values
   file, a systemd unit, a Compose command override or a custom image
   `CMD` — from `-k uvicorn.workers.UvicornWorker` to
   `-k uvicorn_worker.UvicornWorker`.
2. Nothing else changes with it. The two workers behave identically, including
   their logging.

### HTTP access logging is back, and every record carries a request id

No HTTP request had been logged since the server moved to an ASGI worker;
gunicorn's access log does not function under one. The application now writes
its own.

1. Expect one JSON record per request on stdout, on the `reporting.access`
   logger, carrying status, response time, bytes sent, declared content length,
   client address, `X-Forwarded-For`, `User-Agent` and `Accept` as structured
   fields. Check log-volume budgets and any pipeline that parses this stream
   before you upgrade a busy deployment.
2. Every record from every logger now carries a 32-character `correlation_id`
   field, generated per request or taken from a valid inbound `X-Request-ID`.
   A malformed inbound id is replaced rather than echoed.
3. To turn request logging back off without losing anything else, raise the
   `reporting.access` logger to `WARN`. Uvicorn's own, smaller access line is
   silenced by the middleware and does not come back.
4. If you override `logging.conf` via `LOG_CONFIG_FILE` or gunicorn's own
   config, merge the shipped changes into your copy. A file carried over from an
   earlier release declares `gunicorn.access` with no handlers of its own —
   which is what broke access logging — and has neither the `correlation_id`
   filter on the stream handlers nor the field in the formatter's format string.
   It also propagates `gunicorn.error` to root, which logs every error line
   twice.
5. Where `TELEMETRY_OTLP_ENDPOINT` is set, a span per HTTP request now joins
   the chat spans, carrying route, method, status and duration; health check
   URLs are excluded. Tracing that is off stays off — there is no new setting.

## 5.5.0

One additive schema migration (`0014`) and no removed settings. In-chat input
requests are opt-in; the denial budget applies on upgrade and changes how a
denied action behaves by default.

### In-chat input requests from external MCP servers

An external MCP server can now ask the person a question during a tool call and
have the conversation resume from the answer. The capability is off until you
enable it twice.

1. Set `MCP_EXTERNAL_ELICITATION_ENABLED=true` on the web service **and**
   `seizu-temporal-worker`. Interactive turns run on the worker, so enabling it
   on one side only leaves the feature inert.
2. Opt each proxy that should use it into `"elicitation": {"form": true, "url":
   true}` in `MCP_EXTERNAL_PROXIES`. Both kinds default to false. URL requests
   additionally require `user_authorization` with a `reauthorize_url` on the
   same origin as the requested browser URL.
3. Decide whether forms are acceptable for your deployment before enabling
   them. **Submitted values are not redacted from tool results**: an upstream
   may echo them, and they then enter chat history and model context. Forms are
   for ordinary input; credential collection belongs in URL elicitation on the
   external service's own site. The card in chat warns the person not to enter
   passwords, API keys, access tokens or verification codes.
4. Tune `CHAT_ELICITATION_TTL_SECONDS` (default 3600, bounded 1–86400) and
   `CHAT_ELICITATION_MAX_FIELDS` (default and ceiling 32) if the defaults do not
   suit. Expired requests cannot be answered or replayed.

Migration `0014` adds the `chat_elicitations` table and applies automatically.
Detached work — scheduled chats, workflow agent sessions, sandbox sub-agents —
never advertises form capability and keeps the existing recovery flow. See
[external-mcp.md](external-mcp.md#in-chat-input-requests) and
[AGT-055](../dev/decisions/agt/agt-055.md).

### Denied action confirmations are budgeted rather than sticky

Denying a mutating action no longer refuses every later attempt at the same
action for the rest of its confirmation window.

1. An identical action gets one extra prompt after a denial
   (`ACTION_CONFIRMATION_DENIAL_RETRIES`, default `1`). Set it to `0` to keep
   exactly one prompt per action.
2. Five unexpired denials scoped to the user, source and session refuse further
   prompts — including calls with changed arguments — with an error carrying
   `block_reason: confirmation_denial_limit`
   (`ACTION_CONFIRMATION_SESSION_DENIAL_LIMIT`, default `5`, minimum `1`).
3. The window is the existing `ACTION_CONFIRMATION_TTL_SECONDS` (default 1800
   seconds from creation). There is no new timer and no migration.
4. An owner can open a live denied action's confirmation page and allow it, then
   retry the action; execution still validates the caller's current permissions
   and claims the grant once. MCP form continuations cannot reverse a denial.

Already approved grants remain consumable, and outstanding pending
confirmations can still receive decisions. See
[mcp-toolsets.md](mcp-toolsets.md) and
[AGT-054](../dev/decisions/agt/agt-054.md).

## 5.4.0

Two additive schema migrations (`0012`, `0013`); no removed settings. One
default changes behavior.

### MCP action confirmations default to URL elicitation

An MCP client that advertises elicitation support and calls a confirmation-gated
tool is now sent an `InputRequiredResult` pointing at Seizu's own confirmation
page instead of receiving the payload as content.

1. No action is required for clients without elicitation support, or for the
   browser chat UI — both are unaffected.
2. If you run an MCP client you trust to decide on its own (nothing shows that a
   person saw the dialog), set `MCP_CONFIRMATION_ELICITATION_MODE=form` to keep
   the previous in-client dialog, or `off` to restore plain content. `permission`
   picks `form` only for callers already holding `chat:bypass_permissions`.
3. Deploy the setting the same way on the web service and `seizu-temporal-worker`
   if you run headless/scheduled chats that call confirmation-gated tools.

### Per-user external MCP gateway access

Adopting `user_authorization` on an external MCP proxy is optional and new
migrations `0012`/`0013` apply automatically. Read
[external-mcp.md](external-mcp.md) and
[AGT-059](../dev/decisions/agt/agt-059.md) before enabling it in production;
per-user access now goes through delegated OAuth (`auth_mode: user_oauth`).
Shared-token external access (`bearer`/`m2m_jwt` without `user_authorization`)
is unaffected.

### Trace content: prompts need a separate opt-in

If you set `TELEMETRY_RECORD_CONTENT=true` to capture prompts in traces, add
`TELEMETRY_RECORD_PROMPTS=true` as well — the switch now covers model results
and tool input/output only. Both remain off by default.

## 5.2.0 and 5.3.0

No schema migrations and no removed functionality; `SNOWFLAKE_MACHINE_ID` is no
longer read (harmless to leave set). Server-generated identifiers became
UUIDv7 strings in 5.2.0; existing decimal ids remain valid and no data is
rewritten. **Do not stop on 5.2.0** — it shipped with an API-edge validation
regression (new UUIDv7 ids failed chat/confirmation routes' id-shape check with
`422`) that 5.3.0 fixes. Go straight through to 5.3.0 or later.

## 5.1.0

No schema migrations and no removed settings. Two defaults change behavior.

### The MCP graph query rejects risky plans

`graph__query` plans every query as part of the validation pass it already ran,
and now refuses to execute one when Neo4j reports a performance notification, or
when a non-index scan participates in a plan whose largest cardinality estimate
exceeds `MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS` (100,000). The rejection
returns the plan, the estimate and the scan operators so the caller can rewrite
the query.

1. After deploying, watch MCP clients and chat turns for the
   `query_plan_rejected` error code. A bounded scan below the threshold is
   unaffected.
2. Raise `MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS` if your graph plans
   legitimately large, set it to `0` to reject every non-index scan, or set
   `MCP_GRAPH_QUERY_REJECT_UNINDEXED=false` to restore 5.0.0 behavior.
3. Set both on the web service **and** on `seizu-temporal-worker`; the chat
   agent calls this tool from either process.

REST queries, the query console, and authored Cypher-backed toolset tools are
not affected by this policy.

### Model profiles: the assistant stage is now the base model

A profile has one primary base model. Direct assistant calls use it, and every
runtime stage inherits it unless the profile overrides that stage. The separate
`assistant` stage override is gone; an entry stored by 5.0.0 is dropped when the
profile is read, and the primary model governs those calls instead.

1. Open each model profile and re-check any that set an `assistant` override.
   Nothing fails, but the model in effect for direct assistant calls may change.
2. `router` and `verifier` are now overridable stages, and
   `CHAT_LLM_WORKER_SUMMARY_MODEL` is a new deployment setting for the
   worker-summary pass. Both are optional; empty inherits as before.
3. `CHAT_LLM_MODEL` may now be left empty when an enabled **default** profile
   exists — the profile supplies every stage. Keep it set if you have no
   profiles, or as the fallback for turns that run without one.
4. `seizu-temporal-worker` now validates chat model ids at startup, the same way
   the web service does, and it validates every enabled profile's primary,
   economy and stage-override ids as well as `CHAT_LLM_ROUTER_MODEL`,
   `CHAT_LLM_WORKER_SUMMARY_MODEL` and `SANDBOX_LLM_MODEL`. A model id LiteLLM
   cannot resolve now fails the worker at startup rather than the first turn
   that needs it. Deploy the worker before or with the web service and check its
   logs.

### Seeding model profiles

Model profiles are now part of the seedable configuration. `seizu export` emits
a top-level `model_profiles:` section, and `seizu seed` reconciles it by exact
profile **name** — ids are server-generated and are deliberately not exported.
Seeding never deletes a profile, and no profiles are seeded by default, so an
existing deployment needs no action here. If you adopt the section, remember
that exactly one enabled profile must be the default; the seeder writes the
declared default first so the store is never left without one.

## 5.0.0

### Standing up Temporal for chat

Interactive chat turns, scheduled chats, and the session reaper all execute as
Temporal workflows in this release. `CHAT_ENABLED=true` without a reachable
Temporal server leaves chat unable to admit a turn.

1. Provision a Temporal server and namespace reachable from both the web service
   and `seizu-temporal-worker`, and set `TEMPORAL_ADDRESS`, `TEMPORAL_NAMESPACE`,
   and `TEMPORAL_TASK_QUEUE` identically on both.
2. Give the worker the same chat configuration the web service has:
   `CHAT_ENABLED`, `CHAT_SCHEDULES_ENABLED`, `CHAT_SCHEDULE_TIMEOUT_SECONDS`,
   `CHAT_LLM_*`, `CHAT_CHECKPOINT_*`, the sandbox settings, and the external MCP
   proxy definitions and token environment variables. A worker missing any of
   these fails the turns that need them, not startup.
3. Remove the `seizu-scheduled-chats` service and any supervisor entry for
   `python -m reporting.scheduled_chats`; both are gone. Remove
   `CHAT_SCHEDULES_POLL_SECONDS`.
4. Update any client of `POST /api/v1/chat/stream` or
   `GET /api/v1/chat/stream/{thread_id}` before deploying. Sending is now
   admit-then-attach: `POST /api/v1/chat/threads/{thread_id}/turns` with an
   idempotency key, then `GET /api/v1/chat/turns/{turn_id}/stream`, with
   `POST /api/v1/chat/turns/{turn_id}/cancel` to stop and
   `GET /api/v1/chat/threads/{thread_id}/turns/active` to reattach after a
   reload.
5. Size `TEMPORAL_MAX_CONCURRENT_ACTIVITIES` for the fleet before enabling
   distributed plan steps at scale; `CHAT_ORCHESTRATOR_MAX_PARALLEL` bounds one
   turn, this bounds the cluster.

### Chat settings that changed meaning

Apply these before starting the release; a stale value is silently the old
intent, not an error.

- `CHAT_LLM_CONTEXT_MAX_CHARS` is no longer read. Set
  `CHAT_LLM_CONTEXT_MAX_TOKENS` (default 40,000) instead. Context is budgeted in
  tokens against the model's own window.
- `CHAT_RUN_COST_BUDGET_USD` now defaults to `2.00` where it was unlimited. This
  is the runaway guard; raise it deliberately rather than discovering it in a
  stopped run.
- `CHAT_LLM_MAX_TOKENS`, `CHAT_ORCHESTRATOR_PLANNER_MAX_TOKENS`,
  `CHAT_RUN_TOKEN_BUDGET`, and `CHAT_RUN_MAX_LLM_CALLS` now default to `0`,
  meaning derive from the model and the plan. A value carried over from a
  previous deployment still pins the old number — including
  `CHAT_LLM_MAX_TOKENS=4096`, which starves the planner on a reasoning model and
  silently collapses every plan to one step.
- `SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS` is replaced by
  `SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS_FILE`, naming a hash lock. If you
  set `SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE`, re-run
  `make lock_proxy_requirements` and `make build_proxy_template`: a template is
  now used as built and a run installs nothing over it.

### Scheduled queries become workflows

**Existing definitions need no migration.** A workflow is the same record under
a new name: same ids, same version history. A scheduled query is projected into
a workflow automatically — its Cypher becomes the first stage, with an output
named `query`, and each of its actions becomes a stage after it. Nothing is
copied or rewritten, and `/app/scheduled-queries/<id>` redirects to
`/app/workflows/<id>`.

What a workflow adds is shape: ordered stages, several activities running in
parallel within one stage, and named outputs that later stages consume. The old
one-query-then-actions form is the narrowest case of that.

Three things to change on your side:

1. **Seed files.** Rename the top-level `scheduled_queries:` key to
   `workflows:`. A configuration containing both is rejected — the loader
   refuses rather than guessing which one wins.
2. **`SCHEDULED_QUERY_MODULES`.** Renamed to `WORKFLOW_ACTIVITY_MODULES`; the
   old name is accepted for one release.
3. **The `seizu-scheduled-queries` service**, if you run one, is gone. The
   `seizu-temporal-worker` owns both scheduling and execution. See
   [Standing up Temporal for chat](#standing-up-temporal-for-chat) if you have
   not deployed it yet.

The `/api/v1/scheduled-queries` REST routes, `seizu scheduled-queries` CLI, and
`scheduled_queries__*` MCP tools remain aliases for one release. Note that they
list **only** definitions still expressible in the old single-query-plus-actions
shape: a workflow with parallel activities or multiple query stages will not
appear through them, so scripts that enumerate definitions should move to
`/api/v1/workflows` before you build anything multi-stage.

One case does need manual work: a definition saved under the superseded
feature-branch `inputs`/`activities` shape cannot be projected and raises on
read. Recreate or reseed those. Everything installed from a released version is
unaffected.

See [Workflows](workflows.md) for the stage model.

### Skillsets become plugins

Existing skillsets are projected into one plugin per skillset at startup, with
their existing `skillset__skill` prompt names preserved, so agents calling them
keep working. The `/api/v1/skillsets` REST routes, the `skillsets__*` MCP tools,
the CLI commands and the permission names remain compatibility aliases for one
release. See [Agent Plugins](agent-plugins.md) for the package format they are
projected into.

### Reviewing roles before the plugin permissions land

`plugins:read` / `plugins:write` / `plugins:delete` imply the legacy
`skillsets:*` and `skills:*` permissions, but the reverse now requires **both**
legacy permissions. Audit user-defined roles that grant one and not the other:
before this release such a role silently expanded to `plugins:write`, which
grants package installation. Decide separately who should hold the new
`model_profiles:read` / `:write` / `:delete` permissions, which the built-in
Admin role receives.

### Migrating from DynamoDB to PostgreSQL

The release that removes the DynamoDB backends is a hard storage boundary. Do
not point it at an empty PostgreSQL database and start accepting traffic.

1. On the last release that supports DynamoDB, block external writes and stop
   every Temporal worker. Leave one API process reachable only by the migration
   operator, then take recoverable backups of the application table, checkpoint
   table, and any checkpoint-offload bucket.
2. Run `seizu export --config /safe/path/seizu-export.yaml` against that
   isolated API, then stop it. The export contains the durable product
   configuration supported by seed/export: spaces, reports, workflows,
   toolsets, skillsets, and their cross-references. Preserve this file with the
   database backups.
3. Provision and back up two PostgreSQL databases: one for `SQL_DATABASE_*`
   and one for `CHAT_CHECKPOINT_DATABASE_*`. Start this release with
   `CHAT_CHECKPOINT_CREATE_TABLE=true` and without any removed backend or
   DynamoDB checkpoint settings; Alembic upgrades the application schema and
   LangGraph creates the checkpoint schema.
4. Import the exported configuration with `seizu seed --force --config
   /safe/path/seizu-export.yaml` and verify report, workflow, space, toolset,
   and skillset counts before reopening traffic.

User profiles are rebuilt from the identity provider on the next authenticated
request. Query history, user-defined role history, action confirmations,
scheduled/chat run transcripts, and report version history are not represented
by the seed/export format. If those records are retention requirements, remain
on the last dual-backend release and perform a deployment-specific database
migration before upgrading. The PostgreSQL-only release deliberately refuses
stale backend settings instead of pretending those records were copied.

Existing DynamoDB LangGraph checkpoints and their offloaded objects are not
migrated. Conversation history therefore starts empty on PostgreSQL; remove the
corresponding chat-session records during a deployment-specific migration so
the sidebar cannot point at missing checkpoints. Keep the old tables and bucket
unchanged until the verification window closes.

Rollback means stopping all new writes, restoring the pre-cutover backups, and
redeploying the last release that supports DynamoDB. Never point that older
release at data written by the PostgreSQL-only release.

Startup rejects `REPORT_STORE_BACKEND`, `CHAT_CHECKPOINT_BACKEND`, and all
removed persistence-specific DynamoDB/S3 settings even when they contain the old
SQL-selecting values. This makes an incomplete cutover fail before any schema or
application write.
