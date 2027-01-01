# Changelog

All notable changes to Seizu are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **The chat assistant does sandbox work itself** (#486). It runs Python and shell commands and queries the graph
  directly, instead of starting a sandbox agent for each task.
- **A separate agent is now a full chat agent** (#486). `agent__delegate` replaces `sandbox__delegate`, and works without
  a sandbox. The agent has the same skills, tools and permissions as the assistant, asks you to approve changes, and
  reports what it was missing instead of working around it. It cannot start agents of its own. Skills that list
  `mcp__seizu__sandbox__delegate` keep working; update any that name `sandbox__delegate` in their instructions.
- **Skills decide which tools the assistant can reach** (#486). With progressive disclosure on, a tool that no enabled
  skill declares is not available in chat, and disabling a skill takes its tools out of chats that had loaded it. The
  core graph tools and the sandbox need no skill. A plan step that needs any other tool loads a skill that declares it
  first. If chat should use a tool, add it to a skill's `allowed-tools`.
- **The assistant says at once when it lacks the ability to do something**, instead of looking for another way.
- **Oversized tool results are saved to the sandbox for every agent**, not only the sandbox agent, when the sandbox is on.
- **`agent__delegate` is in a new `agent` group of `MCP_ENABLED_BUILTINS`** (#486). If you set that variable, add `agent`
  to let chat start separate agents. Chat uses the sandbox only if the list includes `sandbox`, as before; both are on
  by default.
- **Sandbox settings changed** (#486). `SANDBOX_CORE_TOOLS` is now `CHAT_CORE_TOOLS` and applies to every agent; the old
  name is still read. `SANDBOX_TIMEOUT_SECONDS` bounds one command, and the new `CHAT_SUBAGENT_TIMEOUT_SECONDS` (600)
  a whole separate agent. `CHAT_LLM_MAX_AUTO_ACTIONS` is now 50, was 12. `SANDBOX_DIRECT_TOOLS_ENABLED` and
  `SANDBOX_STUCK_REPEAT_LIMIT` are gone.
- **A chat turn's details are split into Plan, Tool calls and Thinking tabs** (#483). The block opens on the plan, which
  shows every step's state as the turn works, including steps not started yet, and why a step failed. Each step links to
  its own tool calls and thinking, and the block's header gives progress when it is closed.
- **The assistant's icon in chat is the Seizu mark** instead of a robot.
- **The graph panel has two layouts and reads at any size.** Results with a direction open as **Layers** of named cards;
  larger graphs open as **Stars**, whose names keep their size and multiply as you zoom in. Nodes that differ only in
  name fold into a stack with its count, **Find a node** searches the graph, and a node's details list what it is
  connected to, with **Fold** and **Expand** for each relationship. A hub's many lines gather into branches. On a phone,
  layers run down the page and more is folded, so cards stay readable. The controls that spread nodes apart are gone.
  Large graphs are laid out in the background, and above about 500 nodes and 500 relationships, after folding, the tab shows totals until you choose **Draw anyway**.
- **External MCP tool lists are stored in PostgreSQL and refreshed in the background.** Every worker shares them, and
  opening chat refreshes them ahead of the first message, so turns rarely wait for a gateway to list its tools.
  `MCP_EXTERNAL_DISCOVERY_TTL_SECONDS` (now 60, was 0) sets how often an active user's lists are refreshed, and the new
  `MCP_EXTERNAL_DISCOVERY_MAX_AGE_SECONDS` (3600) the oldest that may be used. A tool a user gains or loses can take
  that long to show up; calls are still checked every time. Set the first to `0` for the old behavior. Adds a table
  (migration `0024`).
- **Query console history is grouped by query.** Running an edited query, or refining it with Ask, adds to that query's
  own history instead of the top-level list, each run showing what it changed, and **New query** starts another.
  The sidebar shows a query's latest five runs, and a **History** tab beside the results lists them all.
  Queries can be renamed. Existing entries each become a query of their own (migration `0025`). The API gains
  `GET /api/v1/query-threads` and `PATCH /api/v1/query-threads/{thread_id}`, and `thread_id` on running, generating and
  listing queries.
- **The query console asks and edits in one box.** The **Cypher | Ask** switch and **Refine** are gone: the question
  field and the editor are always there, with one button that asks when there is a question and otherwise runs the
  query. Asking again changes the query in the editor. **New query** is now the **+** in the side panel's header.
- **The chat model libraries are updated**: `langchain-litellm` 0.12.0, `litellm` 1.115.0, `langchain-core` 1.9.6,
  `langgraph` 1.3.6, `openai` 3.76.1 and `mcp` 2.4.1. Existing chats keep working and there is no migration.
- **No temperature is sent with a call that asks for reasoning.** `CHAT_LLM_TEMPERATURE` still applies to other calls.

### Fixed

- **`MCP_ENABLED_BUILTINS` in `.env` reaches the Docker Compose services.** It was never passed on, so every group stayed
  enabled. If yours is set, check that the list is what you want before you upgrade.
- **The seeded `claude-opus` model profile names a model that exists.** Its Haiku model did not, so chats using it never
  planned. Run `make seed_dashboard` to update it, or change the model in the profile.
- **Multi-step plans can use every skill.** With more than 30 enabled, the planner was never told about the rest.
- **Chat sees why a model stopped answering.** The previous `langchain-litellm` dropped the finish reason from streamed
  responses, so an answer cut off at its output limit was recognized only by counting tokens.
- **Reasoning levels reach newer Claude models as chosen.** At the default output cap, `low` was sent as `high` and every
  level above it as `xhigh`, so chats on those models thought, and cost, more than their profile said. If you raised or
  lowered a level to compensate, set it again.
- **A reasoning level the model does not accept no longer fails the call.** The closest one it accepts is sent, so routing
  works on OpenAI models that cannot turn reasoning off, such as `gpt-5`.
- **Claude keeps its reasoning between the tool calls of a turn** instead of starting over after each one.
- **A plan step skipped for budget no longer shows as completed** when a chat is reloaded.
- **Chat turns spend less time listing external MCP tools.** One gateway that needed signing in made Seizu list the
  tools of every gateway again each time a turn needed them. Gateways are now asked at the same time, a failing one is
  asked once per stage of a turn, and planning no longer lists everything twice.
- **A long chat turn no longer loses its E2B sandbox part way.** `SANDBOX_SESSION_TIMEOUT_SECONDS` now counts from the
  sandbox's last use, not from when it opened. Keep it well above `SANDBOX_TIMEOUT_SECONDS`.
- **A chat turn no longer ends with a blank answer** when the model's last reply is only whitespace. It is asked once
  more, and otherwise the turn says what ran.
- **Chat answers show when they finished, not when they began** (#476). An answer still being written shows no time.
- **`MCP_EXTERNAL_DISCOVERY_TTL_SECONDS` reaches the containers** when it is set in `.env` for the Compose stack.

## [8.0.0] - 2026-12-27

Cartography can now inventory several OCI registries in one run, limited to an
allowlist that the operator sets on the worker. An expired session shows a
banner instead of page errors, and a skill can use an external MCP server
without declaring it in its package.

**This is a major release, because `oci_registry` syncs configured by hand must
be replaced.** If you run any cartography syncs, upgrade the cartography worker
to 0.146.0.4 first: older workers refuse syncs from this release. Read
[the upgrade steps](docs/root/install/upgrading.md#800) first. There are no
database migrations.

### Changed

- **Breaking: `oci_registry` syncs take their registries and repositories from a query** (#469, #474), and the cartography
  worker reads only the registries in its `CARTOGRAPHY_OCI_REGISTRIES` allowlist. One run can cover several registries.
  Replace runs configured by hand. See
  [Configuring the OCI registry allowlist](docs/root/install/cartography-sync.md#configuring-the-oci-registry-allowlist).
- **The cartography plugin is 0.146.0.2 and its worker 0.146.0.4** (#474). The Trivy worker is 0.77.0.4. Both workers
  now write their logs as JSON.
- **A skill can use an external MCP server without an `mcp.json` entry** (#470). In the default
  `MCP_EXTERNAL_PLUGIN_URL_MATCH_MODE=none`, `mcp__<server>__<tool>` in `allowed-tools` uses the proxy named
  `<server>`, and the skill editor no longer asks for the entry. A skill that was hidden only for want of
  one appears to users who have its tools, and its saved `undeclared_mcp_server` warning is no longer shown.
  `lax` and `strict` still need the entry.
- **Chat no longer shows an empty response while the assistant is working** (#472). The `...` placeholder, its
  timestamp and the copy button are gone; the response appears once it has text or details to show.

### Fixed

- **An expired session shows a banner with a sign-in button instead of page errors** (#473). A request
  refused for an expired token is renewed and sent again where possible, and an overdue renewal is made
  as soon as the computer wakes or reconnects. When the session is over, the page stays as it was until
  you choose to sign in again. If a different account signs in from another tab, the page asks for a reload
  rather than continuing as that account.
- **Opening Seizu without a session shows a sign-in page** (#473) instead of going straight to the identity provider.
- **A sign-in left waiting at the identity provider no longer ends in `Missing OAuth state cookie`** (#473). It can be
  finished for up to an hour instead of five minutes, and after that you get a page with a sign-in button.

## [7.0.0] - 2026-12-24

Agent Plugins are now the only place skills are kept: skillsets are gone, and
skills are written in chat and over MCP as part of their plugin. Workflow runs
show all of their errors in one place, and no longer drop rows without saying
so. Trivy scans support multi-platform images and say why an image was not
scanned.

**This is a major release.** Before you upgrade, check that edits made to
skillsets reached their plugins, and update skills, seed files, scripts and roles
that use skillsets. Read [the upgrade steps](docs/root/install/upgrading.md#700)
first. One data-only migration (`0023`) applies at startup.

### Removed

- **Breaking: skillsets are removed, and Agent Plugins hold every skill** (#460). The skillset pages,
  `/api/v1/skillsets`, `seizu skillsets`, the `skillsets__*` tools, the `skillsets:*` and
  `skills:read`/`write`/`delete` permissions, and `skillsets` in seed files are gone. Stored roles are
  moved to the plugin permissions. **Check before you upgrade:** an edit made to a skillset may never have
  reached its plugin, and a skill that needs a `skillsets__*` tool is hidden until it names the new one. The seeded
  `skill_authoring` plugin is replaced by `plugin_authoring`.
  See [the upgrade notes](docs/root/install/upgrading.md#700).

### Added

- **A workflow run lists all of its errors in one place** (#465). A run that failed or completed with errors opens
  with every error from every stage, grouped by cause, such as the images a scan refused. Selecting one opens
  its activity, and an activity that completed with errors now says so. The run detail API returns the list
  as `errors`. Errors from activity results are shown only to those who can edit the workflow. Workflow
  plugins can name their errors with `WorkflowSpec.item_errors`.
- **Skills can be written from chat and MCP as part of their plugin** (#460). `plugins__create`,
  `plugins__update`, `plugins__get_skill`, `plugins__create_skill`, `plugins__update_skill`,
  `plugins__delete_skill` and `plugins__render_skill` replace the `skillsets__*` tools. Each change is a
  revision of the plugin, and keeps the rest of its package.
- **Built-in and external toolsets can be looked up from chat and MCP** (#459). `toolsets__list`,
  `toolsets__list_tools` and `toolsets__get_tool` returned only user-defined toolsets. They now include
  Seizu's own tools and those of external MCP servers, which MCP clients can see but still not call. Each
  tool has a `tool_name`, the name it is called by. See
  [external MCP servers](docs/root/install/external-mcp.md).
- **Trivy scans support multi-platform images** (#462). An image named by a tag or by the digest of a
  multi-platform index is looked up first, and the image of one platform is scanned. A row's `platform`
  chooses it, or `TRIVY_DEFAULT_PLATFORM` on the Trivy worker. Images named by tag are now skipped
  while a scan of what the tag stands for is recent. Needs Trivy worker 0.77.0.2.
- **Image scans say why an image was not scanned** (#462). `reason` is a code, such as `registry_not_allowed` or
  `timed_out`, in the activity's output and in the graph, which also has the platform that was asked for. **If you enabled graph sync's Image scans dataset, it
  is copied after the upgrade without asking again**: see
  [the upgrade notes](docs/root/install/upgrading.md#what-graph-sync-copies-after-this-upgrade).

### Changed

- **The Graph Sync page says "Not synced" instead of "Never synced"** (#462), as a later release can add to what a
  dataset copies. The upgrade notes now list what each release adds.
- **A workflow activity that runs a skill fails if the skill is missing** (#460), instead of running
  without it.

### Fixed

- **A workflow run that drops rows over its limits says so** (#466). It ended as completed, so
  `trivy_image_scan` could leave images unscanned without a sign. It now ends as completed with errors, which
  say which activity dropped rows, over which limit, and how many if that is known. For a limit
  set on purpose, such as a "top 10" report, select the new **Drop extra rows without an error**. See
  [Rows over the limits](docs/root/install/workflows.md#rows-over-the-limits).
- **Workflow row limits can be raised in the Docker Compose stack** (#462). `docker-compose.yml` passed
  `WORKFLOW_QUERY_MAX_ROWS` to the Temporal worker only, so the web app still refused more than 200 rows. It now
  passes that and `TEMPORAL_WORKFLOW_MAX_RESULT_ROWS` to both, and `WORKFLOW_RESULT_MAX_BYTES` to the worker.
- **Failed and refused scans of images named by tag reach graph sync** (#462), when the image's digest is known.
- **The toolsets API answers 502 when an external MCP server can't be reached** (#459), instead of 500.
- **Approval requests for `plugins__*` tools say what they do** (#460). Installing and deleting a plugin both asked
  to "update" it.

## [6.1.0] - 2026-12-23

Scan container images for vulnerabilities with Trivy, and load the results into
the graph beside cartography's. Workflow plugins can now keep their own database
tables and offer them to graph sync. This release also stops installing
`orjson`, which has a critical advisory and no fixed release.

**If you run cartography syncs, upgrade the cartography worker to 0.146.0.1
first:** 0.146.0 refuses syncs from this release. Nothing is removed, and no
setting is required. The Temporal worker creates the bundled Trivy plugin's
tables at startup. See [the upgrade notes](docs/root/install/upgrading.md#610).

### Added

- **Scan container images with Trivy** (#446, #449). The new `trivy_image_scan` workflow activity
  scans the images a query returns and writes their reports to S3 or a directory, where
  cartography's `trivy` module can load them into the graph. It is a bundled workflow
  plugin, `seizu-trivy-worker-plugin`, and needs the separate
  `ghcr.io/mappedsky/seizu-trivy-worker` image, which holds the registry credentials.
  An image named by digest is skipped if it was scanned within the last 20 hours, and
  scanned from its saved SBOM, without downloading it, if it was scanned in full within
  the last 160. One named by tag is scanned in full at every run. **Rescan after
  (hours)**, **Full scan after (hours)** and their `TRIVY_` settings change that.
  See [container image scans](docs/root/install/trivy-image-scan.md).
- **Workflow plugins can keep tables in Seizu's database** (#449). A plugin names a package of
  Alembic revisions, which the Temporal worker applies at startup, and its activities use
  the tables through `database_transaction()`. See
  [workflow plugins](docs/root/dev/workflow-plugins.md#storing-data).
- **Graph sync can copy workflow plugins' records** (#452). A plugin declares datasets of its own
  tables, which an admin enables on the Graph Sync page like Seizu's own. The Trivy plugin
  offers **Image scans**: how the last scan of each image ended, and what its last completed
  one found, linked to cartography's image. If
  graph sync has its own Neo4j user, or creates no schema itself, add the
  [new grants](docs/root/install/graph-sync.md#a-dedicated-user-for-graph-sync-recommended-on-enterprise)
  and run the schema command again before enabling it. See
  [workflow plugins](docs/root/dev/workflow-plugins.md#offering-data-to-graph-sync).
- **Run a workflow plugin from its checkout in the dev stack** (#453) with
  `make plugin_enable PLUGIN=<directory>`, before it is released. See
  [workflow plugins](docs/root/dev/workflow-plugins.md#trying-it-in-the-dev-stack).

### Changed

- **The cartography worker and plugin are 0.146.0.1** (#446). The `trivy` module can read
  its reports from S3, with `CARTOGRAPHY_TRIVY_SOURCE`. The 0.146.0 worker refuses syncs
  from the new plugin, so upgrade the worker before Seizu.
- **In `docker-compose.yml`, the cartography worker reads Trivy reports from the
  `trivy_reports` volume** that the new Trivy worker writes, not from
  `.compose/cartography/reports/trivy` (#446).
- **Reports in a space are listed by name** (#454), instead of in no fixed order.

### Fixed

- **`SEARCH_SUGGEST_TIMEOUT_SECONDS` had no effect in the Compose stack** (#444), because
  `docker-compose.yml` did not pass it to the web service.

### Security

- **Seizu no longer installs `orjson`** (#455), which has open advisories with no
  fixed release, one of them critical (GHSA-x24x-6cph-g679). The LangGraph and LangSmith
  packages that needed it now use `meteorjson`, a maintained fork.
- **`litellm` is 1.101.3** (#445, #448), which fixes GHSA-237m-2qxv-ww7c.
- **`wcmatch` is 13.0** (#451), which fixes GHSA-5fhc-4v76-7q52.

## [6.0.0] - 2026-12-21

Search across everything in Seizu, a query console that writes Cypher from a
question, and Seizu's own records in the graph beside cartography's. The graph
can now be ArcadeDB as well as Neo4j, and chat sandboxes and CVE remediation can
run on Amazon Bedrock AgentCore. Remediation follows its pull requests until
they merge or close. Each user can connect external MCP gateways with their own
account, and AWS KMS can hold the encryption keys.

**This is a major release.** Cartography syncs need a new worker image, CVE
remediation on E2B needs templates you build, and query results identify nodes
by element id. Cartography 0.146.0 also changes how CVEs are stored in the
graph, which can break your own queries. Read
[the upgrade steps](docs/root/install/upgrading.md#600) first. Seven additive
schema migrations (`0016` to `0022`) apply at startup.

### Added

- **Generate Cypher from a question** (#409). The query console's new Ask mode
  turns a plain-language question into one read-only query, validates it,
  repairs it once if needed, runs it, and saves it to your history with the
  question. It makes one model call, or two with a repair, and creates no chat
  session. On by default where chat is enabled (`QUERY_GENERATION_ENABLED`), for
  users with `query:execute` and `chat:use`. Model profiles choose the model and
  reasoning levels it offers. New `POST /api/v1/query/generate`. The console
  also gains a **New query** button. See [query
  console](docs/root/install/query-console.md).
- **ArcadeDB as the graph database** (#438). Seizu runs on ArcadeDB 26.12.1 or
  later over Bolt, with `GRAPH_DB_ENGINE=arcadedb`; Neo4j stays the default.
  `make arcadedb` switches the dev stack. See [graph
  engines](docs/root/install/graph-engines.md) and the [security
  guide](docs/root/install/security.md) for each engine's hardening.
- **Remediation follows up its pull requests** (#424). Seizu records every fork
  and pull request CVE remediation creates, opens one pull request for each
  package in a repository, and replaces it when a newer version is needed. A
  Temporal Schedule then watches each one until it merges or closes: it resumes
  CI fixes, resolves conflicts when the base branch moves, and closes pull
  requests that are no longer needed. On by default wherever
  `REMEDIATION_GITHUB_TOKEN` is set. New `GET
  /api/v1/remediation/pull-requests`. See [the pull request
  lifecycle](docs/root/install/cve-remediation.md#pull-request-lifecycle).
- **CVE remediation on Amazon Bedrock** (#417). The coding agent can run on
  AgentCore Runtime in your AWS account
  (`SANDBOX_AGENT_SANDBOX_PROVIDER=bedrock`), and its model calls can go to
  Amazon Bedrock (`SANDBOX_AGENT_MODEL_PROVIDER=bedrock`) with Claude Code,
  Codex or opencode. See [running on
  AgentCore](docs/root/install/cve-remediation.md#running-on-amazon-bedrock-agentcore).
- **AWS KMS for encryption keys** (#415). Session cookies
  (`SESSION_TOKEN_KMS_KEY_ID`) and the external MCP token vault
  (`DELEGATED_TOKEN_KMS_KEY_ID`) can each use a KMS key instead of a local one.
  `python -m reporting.commands.reseal_vault` moves existing vault rows to the
  current key. See [KMS](docs/root/install/kms.md).
- **Workflow plugins** (#440). An installed Python distribution can add
  code-defined Temporal workflows as activity types, through the
  `seizu.workflow_plugins` entry point group. See [workflow
  plugins](docs/root/dev/workflow-plugins.md) and
  [WF-025](docs/root/dev/decisions/wf/wf-025.md). A saved workflow whose
  activity type nothing installed provides now says so in the editor, and its
  runs fail at once instead of retrying a `KeyError`.
- **Cartography 0.146.0** (#439, #442), up from 0.139.0. Scheduled syncs can run
  32 new intel modules: `baseten`, `bbot`, `bitbucket`, `datadog`, `devin`,
  `fireworks`, `fivetran`, `hex`, `huntress`, `jira`, `langsmith`, `miradore`,
  `modal`, `neon`, `netlify`, `notion`, `oci_registry`, `onepassword`,
  `opsgenie`, `orca`, `pylon`, `railway`, `sentra`, `snowflake`, `supabase`,
  `sweet`, `trufflehog`, `wiz`, `zendesk`, `zitadel`, `zizmor` and `zoom`. Their
  credentials are new `CARTOGRAPHY_*` settings in `.env.example`; report-driven
  modules read fixed directories under `/etc/cartography/reports/`. Existing
  modules gain their new options: AWS public SSM parameters and Inspector
  findings for images in use, CVE metadata from KEV, Vulnrichment and EUVD,
  Azure and Microsoft requested syncs, GCP organization and folder exclusions,
  GKE clusters for the Kubernetes module, Databricks on Azure, Okta OAuth
  service apps (`okta_client_id` with `CARTOGRAPHY_OKTA_PRIVATE_KEY`) and
  Anthropic workload identity federation. Delegated user authentication for
  Azure and Microsoft is not supported
  ([WF-024](docs/root/dev/decisions/wf/wf-024.md)). The dev permission maps in
  `.config/dev/cartography/` are 0.146.0's; `make up` does not overwrite
  existing copies in `.compose/`. **It changes data in the graph:** the findings
  that report a vulnerability, such as Dependabot alerts, now share one `CVE`
  node instead of each being one. See [the upgrade
  steps](docs/root/install/upgrading.md#cartography-changes-how-cves-are-stored).
- **Search across Seizu** (#429, #432). The top bar's search box suggests
  reports, spaces, workflows, toolsets and tools, plugins and skills, and your
  own scheduled chats by name while you type, and opens `/app/search` on Enter.
  The page has a tab for each section with its count; the All tab shows the best
  few of each. Report results are cards showing where each report matched, with
  the matched words highlighted and queries trimmed to the lines around their
  match; other records are matched on name and description. Each section is
  searched only with the permission its own page needs. New `POST
  /api/v1/search` and `POST /api/v1/search/suggest`; report search results now
  carry `segments` marking the matched words. The UI keeps search terms out of
  URLs, posting them in request bodies, and Seizu's access log and traces redact
  the terms of a `GET /api/v1/search/reports`. Search is indexed: migration
  `0022` adds a stored search vector per table, kept by a trigger, and after
  startup a background task fills it for existing records and builds the indexes
  concurrently, without blocking writes. Autocomplete uses the `pg_trgm`
  extension when Seizu's database user can install it, scanning names otherwise.
  Suggestions start at three letters or digits and stop after
  `SEARCH_SUGGEST_TIMEOUT_SECONDS` (default 1). The store no longer quotes bound
  values in database errors. See
  [STO-019](docs/root/dev/decisions/sto/sto-019.md),
  [STO-020](docs/root/dev/decisions/sto/sto-020.md) and
  [STO-021](docs/root/dev/decisions/sto/sto-021.md).
- **Report search** (#428). `GET /api/v1/search/reports?query=…` and the
  `reports__search` MCP tool search the current version of every report the
  caller can see: names, row headings, captions, markdown and Cypher. Drafts are
  found only by their owner. Runs on PostgreSQL full text; the index is kept in
  the same transaction as each report write (migration `0021`) and built for
  existing reports at startup. `REPORT_SEARCH_TIMEOUT_SECONDS` (default 5)
  bounds one search. See [STO-018](docs/root/dev/decisions/sto/sto-018.md).
- **Graph sync** (#428, #429, #442). Copies metadata of selected Seizu records
  into the graph as `Seizu*` nodes, so they can be joined to cartography's data.
  There are six datasets: public reports, spaces, workflows, toolsets, plugin
  skills, and CVE remediation pull requests. Report contents, queries, workflow
  settings and skill instructions are never copied, and neither are drafts. A
  remediation links to the `CodeRepository` it changes and to the `CVE` nodes it
  addresses there, from any source. Set `GRAPH_SYNC_ENABLED=true` on the web
  service and the Temporal worker, then turn on each dataset on the new **Graph
  Sync** page (`graph_sync:read` and `graph_sync:write`, admin-only), which asks
  you to confirm that everyone who can read the graph may read its data.
  Installations can share one graph, told apart by `SEIZU_DEPLOYMENT_ID`. Graph
  sync can write as its own database user (`GRAPH_SYNC_NEO4J_USER`), so the
  query user stays read-only. See [graph sync](docs/root/install/graph-sync.md).
- **Per-user OAuth for external MCP gateways** (`auth_mode: "user_oauth"`,
  #414). Each user connects a gateway once from Chat Connections (**Connect**,
  **Reconnect**, **Disconnect**), and every request Seizu then makes for that
  user, interactive or scheduled, carries the user's own access token. Seizu
  discovers the gateway's authorization server from its 401, registers itself
  dynamically or uses a pre-registered `oauth.client_id` bound to its
  `oauth.issuer`, and keeps the user's grant in the token vault, refreshing it
  in one process at a time. New settings: `MCP_EXTERNAL_CA_FILE` (an extra CA
  for gateways, added to the system store) and the required
  `MCP_EXTERNAL_OAUTH_REDIRECT_URI`. Migration `0018` adds encrypted client
  registrations. See
  `docs/root/install/external-mcp.md#per-user-oauth-user_oauth`.
- **Token vault for delegated external MCP grants** (#413). A new
  `delegated_tokens` table (migration `0017`, applied automatically) stores each
  user's OAuth grant for an external MCP gateway, encrypted with AES-256-GCM. It
  uses keys from the new `DELEGATED_TOKEN_ENCRYPTION_KEYS` setting
  (`id:base64key[,…]`, first entry current), which must differ from
  `SESSION_TOKEN_ENCRYPTION_KEY` and reach both the web service and the Temporal
  worker. It is required only by `user_oauth` proxies (below). The session and
  OAuth state cookies now encrypt through the same swappable cipher interface,
  with an unchanged wire format, so existing sessions stay valid. See
  [AGT-059](docs/root/dev/decisions/chat-agent.md) and
  [STO-015](docs/root/dev/decisions/report-store.md).
- **Amazon Bedrock AgentCore Runtime as a sandbox provider** (#412). Set
  `SANDBOX_PROVIDER=bedrock` to run each conversation's chat sandbox as an
  AgentCore Runtime session in your own AWS account. Files persist between turns
  in AgentCore session storage (`SANDBOX_BEDROCK_STORAGE=session`) or in an S3
  bucket you own (`s3`), which also survives image upgrades and is swept for
  abandoned sandboxes. The Temporal worker creates and updates the runtime from
  the new `SANDBOX_BEDROCK_*` settings, or, with
  `SANDBOX_BEDROCK_MANAGE_RUNTIME=false`, uses a runtime you manage (for example
  with Terraform), found by `SANDBOX_BEDROCK_RUNTIME_ARN` or name and invoked
  through `SANDBOX_BEDROCK_QUALIFIER`, so a new version can be tested on its own
  endpoint before production moves to it. Seizu checks that the version it is
  served mounts the workspace it expects. See
  `docs/root/install/sandbox.md#amazon-bedrock-agentcore-runtime`.
- **Sandbox image protocol `seizu-sandbox/1`** (#412), the contract a Bedrock
  sandbox image implements: a spec (`docs/root/dev/sandbox-image-protocol.md`),
  a JSON Schema (`schema/sandbox-protocol-v1.json`, regenerated by `make
  schema`) and a standalone conformance checker
  (`scripts/sandbox_image_conformance.py`). The image itself is built outside
  this repository.

### Changed

- **Breaking: the cartography worker is a separately built image** (#441).
  `ghcr.io/mappedsky/seizu-cartography` is replaced by
  [`ghcr.io/mappedsky/seizu-cartography-worker`](https://github.com/mappedsky/seizu-cartography-worker),
  and the `cartography_sync` activity moves to
  [seizu-cartography-worker-plugin](https://github.com/mappedsky/seizu-cartography-worker-plugin),
  included in Seizu's image and package. Both are versioned by cartography
  release, so a deployment can move to another cartography without waiting for a
  Seizu release. The address a module connects to, such as `gitlab_url` or
  `wiz_auth_url`, is now a `CARTOGRAPHY_*` setting of the worker rather than a
  workflow option, because the module's credentials are sent there: a workflow
  with a custom address must be changed. Other saved workflows and settings are
  unchanged. See [the upgrade
  steps](docs/root/install/upgrading.md#the-cartography-worker-is-a-separate-image)
  and [WF-026](docs/root/dev/decisions/wf/wf-026.md).
- **Breaking: query results identify nodes by element id** (#438). In `POST
  /api/v1/query` results, the ids of nodes and relationships are the graph's
  element id strings instead of integers. See [the upgrade
  steps](docs/root/install/upgrading.md#query-results-identify-nodes-by-element-id).
- **Breaking: CVE remediation on E2B runs from templates you build from
  published images, as it does on Bedrock** (#422). The new
  [mappedsky/seizu-e2b-sandbox-image](https://github.com/mappedsky/seizu-e2b-sandbox-image)
  publishes attested images for the coding agent (git, gh, Node.js, uv and the
  Claude Code, Codex and opencode CLIs, all pinned) and the credential proxy,
  with a builder that turns one into a template in your E2B team and checks it.
  `SANDBOX_AGENT_E2B_TEMPLATE` replaces `SANDBOX_AGENT_TEMPLATE` and is required
  on E2B cloud: E2B's own `claude`/`codex`/`opencode` templates are no longer
  the default, and the push sandbox now uses it too instead of downloading `gh`.
  `SANDBOX_AGENT_CREDENTIAL_PROXY_E2B_TEMPLATE` replaces
  `SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE` and is required with the proxy. A
  run is refused while a removed setting is still set. A self-hosted E2B backend
  (`SANDBOX_DOMAIN`) needs no template and still installs the tools itself. See
  `docs/root/install/upgrading.md#e2b-templates-for-cve-remediation`.
- **The MCP graph query rejects large cartesian products on Neo4j** (#438) and
  returns the plan instead, as it already did for other unindexed scans.
  `MCP_GRAPH_QUERY_CARTESIAN_PRODUCTS` sets the policy.
- **Per-user external MCP access is no longer experimental** (#416). The
  validation in [#312](https://github.com/mappedsky/seizu/issues/312) is
  complete, so the Chat Connections page drops its experimental banner and the
  docs drop the designation. The page is redesigned: gateways are grouped by who
  has to act (needs your action, not working, connected, not checked), each with
  its status, recovery action and guidance, and a healthy connection's
  **Reconnect** and **Disconnect** move into its row menu.
- **Connect an external gateway from its toolset** (#416). An external MCP
  toolset whose gateway asks for authentication now shows what is wrong and how
  to fix it (**Connect**, **Reconnect**, **Reauthorize** or **Check
  connection**) in place of a placeholder `seizu_authenticate` tool, and a
  working one names its connection status. A connection started there returns to
  that page; the connect request takes an optional same-origin `return_to` under
  `/app/`.
- **Workers wait for Temporal** (#436), retrying their connection instead of
  exiting when it is not up yet.
- **CI and the dev tools run on Python 3.14** (#437), as the image does. The
  published packages still support 3.12, which CI now tests too.
- **Agent Plugin scripts run through their shebang when the workspace does not
  keep the executable bit**, as on an S3-backed sandbox.
- **Local development reaches every external MCP server through one gateway**
  (#414). The `external-mcp` Compose profile now runs Pomerium Core in front of
  the GitHub, deps.dev, elicitation-tester and new whoami servers, and brings
  the `auth` profile with it. `make external_mcp_enable` writes the matching
  `user_oauth` proxy list, CA path and vault key into `.env`, keeping the old
  file as `.env.bak`; connect each gateway on Chat Connections afterwards.

### Removed

- **The Obot OAuth proxy profile (`external-mcp-oauth`) and `make
  external_mcp_login`** (#414). Seizu's `user_oauth` connect flow replaces both.
- **`make build_proxy_template`, `make lock_proxy_requirements`, and the
  credential proxy's run-time install** (#422). The proxy's LiteLLM is now built
  into the proxy image of
  [mappedsky/seizu-e2b-sandbox-image](https://github.com/mappedsky/seizu-e2b-sandbox-image),
  and the proxy runs only from a template of it, so it needs E2B cloud.
  `reporting/services/sandbox_proxy_requirements.txt` and
  `SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS_FILE` are gone. See
  [WF-011](docs/root/dev/decisions/workflows.md).

### Fixed

- **Back and forward work in the query console** (#434, issue #430). They
  changed the address bar but not the page.
- **A graph connection closed while idle no longer fails the next query**
  (#438). Seizu checks a connection that sat idle for
  `NEO4J_LIVENESS_CHECK_TIMEOUT` seconds (60 by default) before using it.
- **Path results in the graph view** (#409) no longer lay out off-screen when
  several paths share a relationship.
- **List params in a workflow's cartography module runs** (#439). The workflow
  editor saved a list param such as `cve_metadata_src` as its comma-separated
  text, which validation then rejected. It now saves a list.
- **External MCP tools that mirror arguments into headers.** On the 2026-07-28
  protocol, a call now lists the server's tools first, so arguments the tool
  marks with `x-mcp-header` are sent as `Mcp-Param-*` headers. GitHub's MCP
  server refused every repository tool without them. A failed external call now
  logs its error type and JSON-RPC code.

## [5.7.1] - 2026-11-19

A patch release fixing Content Security Policy violations in the built web app.
No migrations, no setting changes.

### Fixed

- **A bundled font was refused by the CSP** (#407). The build inlined the
  smallest JetBrains Mono subset as a `data:` URI, which `default-src 'self'`
  blocks because the policy has no `font-src`. Fonts are now always emitted as
  files; the CSP is unchanged.
- **Every chat page reported a `script-src` violation for `eval`** (#407).
  Zod, which the AI SDK uses, probes for `eval` before compiling object
  parsers. The app now runs Zod in `jitless` mode, which skips the probe, and
  declares `zod` as a direct dependency so the setting reaches the AI SDK's
  copy.

## [5.7.0] - 2026-11-08

A design release. Spaces get a contents page, a bulk add-reports picker and
drag-and-drop between sub-spaces, which can now be put in an order of your
choosing. Workflows, model profiles, tools and agent plugins move from cramped
modals to dedicated editors, and the whole web app gets a pass over its brand
system, surfaces, chat, query console, graph view, mobile layouts and
accessibility. Supply-chain hardening adds a one-week release cooldown to every
dependency resolution. One additive schema migration (`0015`), no new settings,
nothing removed.

### Added

- **Space contents page** (#400) at `/app/spaces/:id/contents`, also what a
  space with no overview opens on. Each sub-space is its own panel with
  permission-gated actions; the sidebar gains a contents link and per-sub-space
  menus (**Add reports here…**, **New report here…**).
- **Add reports picker** (#400). Lists every visible report not already in the
  space, grouped as *Not in a space*, *In another space* and *Drafts*, with
  search and filter chips. Select several and file them into a chosen sub-space
  in one step: a report in another space moves, a draft is published first (its
  owner only, with a warning), and failures stay selected with their reason so
  a retry is one click. The batch runs one report at a time and reloads once.
- **Moving reports between sub-spaces** (#400): drag and drop on the contents
  page and the sidebar (keyboard supported), multi-select with a sticky
  selection bar, and one-click **Move to …** menu targets, all placed
  optimistically. **Move to another space…** works from inside a space too, and
  a report on screen follows its own move rather than landing on "Report not in
  this space".
- **Ordered sub-spaces** (#400, SPC-008). Sub-spaces carry a stored display
  `position`; new ones are appended. Reorder by dragging a panel's grip, from
  the keyboard, or with **Move up** / **Move down**.
  `PUT /api/v1/spaces/{id}/subspace-order` replaces the order as a complete
  list and rejects a stale or partial one with 400; the confirmation-gated
  `spaces__reorder_subspaces` MCP tool mirrors it. Seeding orders an existing
  space's sub-spaces as the YAML lists them, leaving undeclared ones after.
  A reorder does not restamp `updated_at`/`updated_by`.
- **Tool editor page** (#396) at `/app/toolsets/:toolsetId/tools/new` and
  `.../:toolId/edit`. "How agents see it" renders the callable name and
  argument signature live; the query footer lists every `$parameter` the query
  uses, offers one-click **Declare** for undeclared ones and flags declared
  ones that go unused; **Try it** runs the unsaved draft read-only with test
  arguments, applying defaults as an agent call does (needs `query:execute`).
- **Model profile editor page** (#385) at `/app/model-profiles/new` and
  `/app/model-profiles/:id/edit`: primary and economy models in their own
  panels, reasoning levels as an ordered ladder (tick what users may pick, star
  the default), a stage routing table in turn order showing what each stage
  inherits and which override it, with a per-stage reset, and a sticky rail for
  the run cost cap and the enabled/default switches.
- **Fixed severity colors** (#365) for critical/high/medium/low/info in pie,
  bar, graph and table panels, ordered by urgency, so a level never changes
  color with its position in the data. Accepted values and colors are listed in
  the dashboard docs under *Severity values*.
- **Threshold colors take palette names** (#365) — `flare`, `ember`, `aurora`,
  `starlight`, `beacon`, `pulsar`, `night` — rendered in a tone readable in
  both light and dark mode. Any CSS color is still accepted as given.
- **A filter over the query console's schema panel** (#365): node labels,
  relationship types, property keys and indexes.
- **`make lint`** (#355), which `AGENTS.MD` had documented without the target
  existing.

### Changed

- **Workflow details, runs and editor are organized around stages** (#374).
  The details page draws the pipeline as stage lanes and groups each run's
  Temporal activities back into the configured stages; engine bookkeeping
  (definition load, lock, result recording) folds behind a collapsed *Engine
  activities* section. Runs list as a status/started/duration/trigger table, an
  expanded run polls while active, and a run that never started says why
  (waiting on the lock, skipped, or not yet picked up by a worker). The editor
  is a full-screen flow map — trigger, stages, run — with an inspector for the
  selected item and problems marked where they occur.
- **The agent plugin editor is redesigned** (#395). Package contents render as
  a constellation tree with amber marking only staged edits; allowed tools move
  to a dedicated dialog with filtering, an All/Selected toggle and per-toolset
  select-all; phones get a file switcher and a bottom action bar; an explicit
  **Cancel** replaces relying on the back arrow; and the status line names the
  current revision or the one a publish will create.
- **Editors ask before discarding unsaved edits** (#374, #385, #395, #396) —
  workflows, model profiles, tools and plugins.
- **The web app's visual design** (#365). OKLCH tonal ramps and named roles in
  `src/theme/brand.ts` build the MUI palette, with a contrast test; Inter and
  JetBrains Mono are bundled; corners are rounder (8px base, 12px for cards and
  dialogs) and cards are flat and hairline-edged; the top bar shares the
  sidebar's surface. Report headings follow title > row (h2) > panel (h3), with
  markdown headings rebased under the row. Route- and panel-level code splitting
  shrinks the initial load.
- **The graph view is a star chart** (#365), in report panels and the query
  console: nodes are dots sized by degree and colored by group with names
  beside them that give way when crowded; a legend strip lists node groups and
  relationship types with counts and lights each on hover; relationship types
  differ by stroke pattern and their labels show only where they fit; hovering a
  node previews its neighbourhood; the details panel shows only the selected
  item, and starts closed in the console.
- **Chat** (#365). The transcript sits in a readable column without bubbles on
  assistant replies; the composer is compact and auto-growing (**Enter sends**,
  Shift/Ctrl/Cmd+Enter adds a line); sessions are grouped by recency with a
  filter; pending confirmations render inline in the conversation as well as in
  the Confirmations panel.
- **Bypass confirmations moved into the Confirmations panel** (#365), asks for a
  one-time acknowledgement per visit, marks the composer with an amber edge and
  a **Bypass on** chip while active, and **turns off when you leave the page**.
- **The query console editor is a growing composer** (#365): one field that
  starts at one line and grows to 12, with a round run button. **Enter adds a
  line**; Ctrl/Cmd+Enter runs.
- **Mobile layouts** (#365): side panels collapse to a rail or drawer, panels
  stack full-width with legends below charts and graph details below the
  canvas, report filters sit behind a disclosure, and list views render as
  labelled items.
- **Accessibility** (#365): main/nav landmarks and a skip link, hover-only
  affordances reachable by keyboard and visible on touch, keyboard and pointer
  column resizing, a keyboard-operable console resize handle, panel-specific
  info-button labels, list-table headers named by their label alone, and 11px
  minimum graph labels.
- **mypy type-checks against the project's own locked environment** (#355,
  #354) via a `repo: local` pre-commit hook running `scripts/run_mypy.sh`,
  rather than an isolated hook environment holding only pydantic and two stub
  packages. mypy's version now lives in the `dev` group alone, and
  `--ignore-missing-imports` is gone in favor of naming the six untyped packages
  in `setup.cfg`. The 72 errors this surfaced are fixed; none was a live bug.
  Lint on the host now needs `uv` on PATH.
- **Dependencies** — minimum versions raised for Authlib (1.9.1), litellm
  (1.96.2), PyJWT (2.15.0) and LangGraph (1.2.14), with constraint floors for
  aiohttp (3.14.4) and urllib3 (2.8.0). The lock also moves litellm to 1.100.4,
  mcp to 2.2.0, oauthlib to 4.0.1 (a transitive major version), joserfc to
  1.7.6, langgraph-sdk to 0.4.6, langgraph-checkpoint-postgres to 3.1.3 and
  opentelemetry-api to 1.45.1, among routine bumps.

### Security

- **A one-week release cooldown on every dependency resolution** (#381, fixes
  #367): `exclude-newer = "7 days"` for uv, `minimumReleaseAge = 604800` for
  bun, and `uv pip install --exclude-newer "7 days"` for the Sphinx docs
  environment, so a compromised release has time to be caught and yanked before
  a lock or install can pick it up. An urgent fix is admitted per package
  (`exclude-newer-package` / `minimumReleaseAgeExcludes`) rather than by
  shortening the window. The docs venv is built with uv and pinned to
  Python 3.12.
- **The cartography sync worker installs its pip dependencies hash-locked**
  (#380), from a `requirements.txt` regenerated with
  `make lock_cartography_requirements` and installed with `--require-hashes`.
  The dev obot `mcp-oauth-proxy` base image is pinned by digest.

### Fixed

- **Every open PR failed lint without touching the failing file** (#354): the
  mypy hook installed pydantic unpinned, and pydantic 2.14 made three
  `TypeAdapter(...)` sites built from runtime metadata uninferable. They are
  annotated `TypeAdapter[Any]`, and #355 then removed the second dependency
  declaration that let the hook drift.
- **Opening a skill in the plugin editor marked it edited** (#395). Skills are
  compared in normalized form and only real changes are staged.

### Upgrade notes {#upgrade-notes-570}

One additive schema migration and no new or removed settings.

1. **Migration `0015_subspace_position`** adds `subspaces.position`
   (`NOT NULL DEFAULT 0`), applied automatically at startup. Existing
   sub-spaces keep their creation order until someone reorders them.
2. **Expect two keyboard changes.** In chat, Enter now sends and
   Shift/Ctrl/Cmd+Enter adds a line. In the query console, Enter adds a line
   and Ctrl/Cmd+Enter runs.
3. **Bypass confirmations no longer persists across page loads.** It turns off
   when the user leaves the chat page and asks for acknowledgement on first use
   each visit.
4. **Pie and bar panels whose categories are all severity levels change
   color** to the fixed severity palette, ordered Critical to Info.
5. **Building or locking from source needs packages at least a week old.** A
   lock or `bun add` that names a just-released version will report it as
   missing until it ages in.

Full procedures: [Upgrading Seizu — 5.7.0](docs/root/install/upgrading.md#570).

## [5.6.0] - 2026-09-19

Two changes. HTTP access logging, which has been off since the server moved to
an ASGI worker and said nothing about it, is restored as the application's own
job and gains a request id on every record and a span per request; and handing
the default model profile to a profile created earlier no longer fails. No
schema migration, no new settings, nothing removed.

### Added

- **One access log record per HTTP request, carrying the fields the dead
  gunicorn format named** (#336). `AccessLogMiddleware`
  (`reporting/access_log.py`) writes to stdout on the `reporting.access`
  logger: status, response time, bytes sent, declared content length, client
  address, `X-Forwarded-For`, `User-Agent` and `Accept`. They go out as
  structured extras rather than packed into one formatted string, because under
  the JSON formatter a field is queryable and a string is not. It is pure ASGI
  rather than `BaseHTTPMiddleware`, which buffers a response and would break the
  chat turn streams, and it sits outermost so that a response short-circuited by
  an inner middleware — a CSRF rejection, a timeout, an MCP request — is logged
  like any other. Two fields of the old format have no equivalent and are gone:
  remote user (identity is resolved by a route dependency far inside the
  middleware, and the AUDIT records it emits already carry the user) and request
  time (the formatter timestamps every record anyway). Raise the
  `reporting.access` level to quiet request logging on its own.
- **A request id on every record a request produces**, not only on the access
  line (#336). `asgi_correlation_id` owns it and its filter is attached to the
  two stream handlers rather than to individual loggers, so records from
  libraries carry it too; it appears as `correlation_id` in the JSON format and
  keeps all 32 characters, since a truncated id does not survive being grepped
  for across services. A malformed inbound id is replaced rather than echoed,
  and the id is published on the ASGI scope where `request.state` reaches it.
- **A span per HTTP request wherever tracing is already on** (#336), carrying
  route, method, status and duration where they can be correlated with the chat
  spans (`telemetry.instrument_fastapi`). Health check URLs are excluded: they
  are polled on a short interval and a span each can easily outnumber every
  request that carries signal. Like the rest of `telemetry.py` it is idempotent,
  gated on `TELEMETRY_ENABLED` plus `TELEMETRY_OTLP_ENDPOINT`, and never fatal.
  The stdout line is kept beside it rather than left to the spans alone, because
  stdout is still there when a trace backend is not — and whatever makes the
  backend unreachable is often what the requests worth reading about were
  failing on.

### Fixed

- **No HTTP request had been logged since the server moved to an ASGI worker,
  and nothing said so** (#336). Gunicorn's access log does not work under one:
  it never parses a request, so `--access-logfile`, `access_log_format` and the
  `pre_request` hook that minted `X-Request-ID` all produced nothing, and uvicorn
  owned the access line instead. The handoff between the two is where it was
  lost. Gunicorn installs a stdout handler on `gunicorn.access`, then applies
  `logging.conf` as `logconfig_dict`; `dictConfig` removes existing handlers from
  every logger it configures, and `gunicorn.access` declared none of its own,
  relying on `propagate: True` to reach root's handler. The worker then copies
  that — by now empty — handler list onto `uvicorn.access` and sets
  `propagate = False` on the copy, and uvicorn emits an access line only when
  `uvicorn.access.hasHandlers()` holds, which stops there. Access logging was
  therefore off for the life of every process. `logging.conf` now names handlers
  explicitly, which is load-bearing twice over: it is also the fallback, so
  removing the middleware brings uvicorn's own access line back rather than
  losing access logging silently a second time. `access_log_format` and
  `pre_request` are annotated as inert rather than deleted.
- **Every `gunicorn.error` line was logged twice** (#336) — once to its own
  `console_stderr` and again to root's `console_stdout`. Gunicorn sets
  `propagate = False` on that logger itself before applying `logging.conf`, which
  set it back to `True`.
- **Handing the default to a model profile created before the current default
  failed with a 409 reporting a duplicate name** (#335). Both rows are
  ORM-dirty rows of the same table, and one flush orders their UPDATEs by
  primary key rather than by the order they were mutated: `profile_id` is a
  time-ordered UUIDv7, so the row gaining the flag was written first and tripped
  the `uq_model_profiles_default` partial index while the old default still held
  it. The rows losing the flag are now flushed before the row gaining it, and
  the create path takes the same explicit ordering rather than surviving on
  SQLAlchemy emitting UPDATEs ahead of INSERTs within a flush. The existing
  coverage missed this because its update case re-defaulted a profile that was
  already the default, so no row ever had to be cleared.

### Changed

- **The gunicorn worker class is now `uvicorn_worker.UvicornWorker`** (#336),
  from the `uvicorn-worker` distribution upstream points at; the in-tree
  `uvicorn.workers` module is deprecated and warns on import. Its logging
  behavior is byte-identical, so it fixes nothing here on its own. A deployment
  that names the worker class itself must update it.
- **`telemetry.configure()` runs whether or not chat is enabled** (#336). The
  per-request HTTP spans need the tracer provider installed either way, and it
  already gates itself on `TELEMETRY_ENABLED` and is idempotent.

### Upgrade notes {#upgrade-notes-560}

No schema migration, no new settings and nothing removed. Three new
dependencies (`asgi-correlation-id`, `uvicorn-worker`,
`opentelemetry-instrumentation-fastapi`), so rebuild rather than restart.

1. **Update the worker class if your deployment names it.** It moves from
   `uvicorn.workers.UvicornWorker` to `uvicorn_worker.UvicornWorker`. The
   shipped `Dockerfile` and dev entrypoint are already updated; a Helm values
   file, systemd unit or compose override that sets `-k` is not.
2. **Expect HTTP access records again.** One JSON record per request on stdout
   from `reporting.access`, plus a `correlation_id` field on every record from
   every logger. Log-volume budgets and any pipeline that parses these streams
   should be checked before the upgrade, and `reporting.access` can be raised to
   `WARN` on its own to turn request logging back off.
3. **Merge the `logging.conf` changes if you override it.** A file carried over
   from an earlier release keeps the handler-less `gunicorn.access` logger that
   caused this, and has no `correlation_id` filter or format field.

Full procedures: [Upgrading Seizu — 5.6.0](docs/root/install/upgrading.md#560).

## [5.5.0] - 2026-09-14

This release lets an external MCP server ask the person a question in the middle
of a tool call and resume the turn from the answer, makes a mis-clicked denial
recoverable, and puts the frontend back under `StrictMode` with the state that
was hiding behind an effect derived instead. One additive schema migration
(`0014`); one default changes behavior — a denied action now gets one extra
prompt, and a session's denials are budgeted — and nothing is removed.

### Added

- **An external MCP server can ask for input mid-call, and the turn resumes
  from the answer** (#324). A modern (2026-07-28) interactive call that elicits
  is parked rather than cancelled: the request is stored as a bounded
  owner-scoped group (migration `0014`), the turn ends, and chat renders a card
  per request naming the server, the tool and its question — a form with Submit,
  Decline and Cancel, or a URL card showing the destination host. Answering the
  last card in a group resumes the original call with its own arguments and the
  upstream's opaque continuation state, so nothing holds a worker slot while
  someone reads the question, and a pending or answered card survives a reload
  (**Continue chat** resumes an answered request whose delivery was
  interrupted). The replay re-checks the caller's current permissions, tool
  discovery and confirmation policy, and consumes the group exactly once;
  declined, cancelled and expired requests are terminal. Off by default: set
  `MCP_EXTERNAL_ELICITATION_ENABLED=true` on the web service **and**
  `seizu-temporal-worker`, and opt each proxy into
  `"elicitation": {"form": true, "url": true}`. Form schemas are a bounded flat
  primitive subset (`CHAT_ELICITATION_MAX_FIELDS`, default and ceiling 32;
  4096 characters per string) rendered as escaped text, and requests expire on
  `CHAT_ELICITATION_TTL_SECONDS` (default 3600). **Submitted values are not
  redacted from tool results** — they can reach chat history and model context,
  so forms are for ordinary input and credential collection stays in URL
  elicitation on the external site. Discovery, detached runs and sandbox
  sub-agents never advertise form capability, and legacy in-call callbacks still
  cancel. Rationale: [AGT-055](docs/root/dev/decisions/chat-agent.md),
  [AGT-056](docs/root/dev/decisions/chat-agent.md),
  [STO-014](docs/root/dev/decisions/report-store.md).
- **A denied confirmation is recoverable** (#320). Denying an action used to be
  sticky by fingerprint, so an honest identical retry was locked out while
  changing one argument prompted without limit. An identical action now gets one
  extra prompt (`ACTION_CONFIRMATION_DENIAL_RETRIES`, default `1`; `0` disables
  retries), and five unexpired denials scoped to the user, source and session
  refuse further prompts — including calls with changed arguments — with
  `block_reason: confirmation_denial_limit`
  (`ACTION_CONFIRMATION_SESSION_DENIAL_LIMIT`, default `5`, minimum `1`). The
  window is the existing `ACTION_CONFIRMATION_TTL_SECONDS`, so there is no new
  timer and no migration. Past either budget, the owner can open a live denied
  action's confirmation page and allow it, and chat's confirmations pane now
  lists **Previously denied** requests with the same Allow/Deny controls;
  execution still validates current permissions and claims the grant once. MCP
  form continuations never reverse a denial or open a retry prompt. Rationale:
  [AGT-054](docs/root/dev/decisions/chat-agent.md).
- **Model profiles and workflow history join the shared list conventions**
  (#330, #332). Model profiles get search, a status filter, a row menu, a
  confirmation dialog for delete and a `/app/model-profiles/:id/history` page
  whose rows show a revision's complete settings or restore it as a new version
  — one dialog and one payload builder serve both a profile and a revision, so
  restoring cannot drift from editing. `WorkflowHistory` was the last page
  rendering stacked cards over a raw fetch; it moves onto
  `ListTable`/`ListViewState`/`RowMenu` with real loading and error states from
  a new `useWorkflowVersionsList`, and one module now holds the trigger and
  pipeline phrasing so the workflows list and its history describe a workflow
  identically.
- **A local OpenTelemetry collector, toggled like the other optional services**
  (#330). `make otel_enable` / `make otel_disable` (then `make down && make up`)
  select the `tracing` Compose profile, point telemetry at
  `http://otel-collector:4318/v1/traces` and write span batches to
  `.compose/otel/spans.jsonl`; disabling clears only the local endpoint and
  preserves a configured remote one. `make down` now takes every profile down,
  so the documented disable-then-restart sequence no longer leaves optional
  services running.
- **The elicitation tester runs in the stack** (#324), as an `external-mcp`
  profile service on a published port — both sides need to reach it — with two
  proxies, because one endpoint cannot serve both protocols. The bundled
  `elicitation-testing` Agent Plugin declares their tools so the scenarios are
  reachable under progressive disclosure, and **ships disabled**: its skills are
  useless, and their declared dependencies unresolvable, wherever the tester is
  not running. A standalone fixture (`scripts/elicitation_mcp_server.py`) covers
  the same paths without it.

### Changed

- **The app renders under `StrictMode` again, and
  `@eslint-react/set-state-in-effect` is an error** (#329). That rule stood at
  133 findings across 31 files, each a value that follows a prop, a route
  parameter or a fetched result copied into state by an effect watching it — so
  the first render after the input moved showed the previous value, and the
  correcting effect ran twice under the double-invoke. They are now derived:
  `src/hooks/useAsyncResource.ts` packages the request-key shape the list and
  detail hooks share (`loading` means "the settled result is not an answer to
  the request this render is asking for"), drafts carry the value they were
  typed against, dialogs mount their form per open behind a `key`, and the
  measured toolbars use a callback ref. `react-helmet` — unshipped since 2020,
  built on a library that registers during render — is replaced across all 26
  call sites by `src/components/PageTitle.tsx`, which hands the tab title back
  when the last one unmounts and warns in development if two mount at once.
  Rationale: [UI-001 – UI-004](docs/root/dev/decisions/frontend-state.md).
- **A new conversation opens on the session rather than on its first turn**
  (#330). Asking the landing's question waited on two requests before anything
  moved: the text left the composer and nothing took its place. Navigation, the
  seeded question and the sidebar entry now happen on the session's own
  response, the admission is requested before anything re-keys and awaited
  after, and a turn that was never admitted leaves the question on screen in a
  conversation that exists. That exposed the real delay — measured against a
  freshly restarted web service, admission took 3.5s on the first request each
  worker served and 30ms on every one after, almost all of it the deferred
  `import litellm` behind the first model-capability lookup plus the Temporal
  client connect. `warm_chat_dispatch` moves both to startup (it warms an
  import rather than resolving a model, so startup gains no database read) and
  the first admission after a restart now answers in 60ms.
- **The chat page no longer re-renders on every streamed token** (#326). Nothing
  the page does with the chat needs the message subscription, so it builds the
  `Chat` instance and subscribes to nothing; `ChatTranscript` owns everything
  derived from messages and `ChatSubscriptionBridge` reports back the four
  values the page still renders from. Measured on one answer at the unthrottled
  50ms cadence: `ChatInterface` 65 renders → 7, `ChatSessionsPanel` 60 → 1,
  `ChatConfirmationsPanel` 60 → 0, and the transcript rows 383 → 67 now that
  only the streaming message re-renders. This is also what removes the
  dev-server "Maximum update depth exceeded": commits finish fast enough that
  the store is no longer rewritten between render and commit, so
  `useSyncExternalStore` stops forcing a synchronous re-render out of each one.
- **Chat connections moved from the main sidebar into the chat panel's own
  footer** (#330), which is where a feature configures itself; the collapsed
  panel keeps it as an icon. The back control now carries the thread in the
  query string and returns to the conversation that opened it — this is the page
  someone leaves to follow a gateway's authorization link, and a reload must not
  cost them the way back. Rationale:
  [UI-006](docs/root/dev/decisions/frontend-state.md).
- **`bun run build` forces `NODE_ENV=production`** (#325). `vite build` picks
  its resolve conditions from `NODE_ENV`, and the dev Compose service exports
  `NODE_ENV=development` — so building from inside it produced a bundle carrying
  React's development runtime. Nothing shipped (the output is gitignored and
  dockerignored), but the backend serves whatever `build/` holds, so a developer
  who built that way browsed a dev bundle at `:8080` believing it was
  production, and a rendering problem measured against one looked like a
  production defect. The streamed-message cadence also drops to 250ms under the
  dev server only; production keeps the responsive 50ms.

### Fixed

- **The turn that summarized an answered input request could answer with
  nothing** (#328). The resume turn ran with no tools at all while the base
  system prompt requires a post-action answer to arrive through
  `respond_to_user` — so the model called it, the call was dropped along with
  the tools it was never given, and `content` was empty. An empty assistant
  message is dropped from history, so the turn vanished on reload and the parked
  tool detail reverted to awaiting: live delivery showed the settled result and
  a reload took it away. The finish tool is now offered and its answer read, and
  a turn that still produces nothing reports the tool result rather than
  persisting an empty message. Measured through a browser: before, one run in
  three lost its answer; after, three of three keep it. Rationale:
  [AGT-057](docs/root/dev/decisions/chat-agent.md).
- **Choosing a node label in the query console's schema panel re-ran its query
  forever** (#329). The console derived what to run from `location` during
  render, and a finished query publishes its own `?h=<id>`; `navigate` reaches
  the router a commit after the state set beside it, so there was a render in
  which the URL and the run disagreed and read as "the user asked for a history
  entry". The dev database recorded one such query 222 times, once every ~2.5
  seconds — its own duration, each run started by the previous one finishing,
  and nothing ever settled so no results appeared. What the console runs is now
  explicit state changed only by what the user did, and the address bar
  re-enters through one effect that adopts a `?h=` the page did not publish.
  Rationale: [UI-005](docs/root/dev/decisions/frontend-state.md).
- **A report panel resent its last query when its `cypher` or report token
  moved** (#329), which logged `POST /api/v1/query/adhoc 422` whenever the
  console switched from an ad-hoc query to a history entry: the effect that
  dispatches built the request body from the render that happened to dispatch
  it, with `cypher` and `reportToken` in its dependency list, so selecting a
  history entry resent the settled request as `{"params": null}` against a
  required field. A request now carries the cypher and token it was made with,
  and a token rotation or a capabilities refresh no longer resends every panel's
  query behind its back.
- **`ReportVersionView`'s version-qualified tab title was silently overwritten**
  (#329) by the nested `ReportView`, and `SpaceDetail` fought the report pane
  for the same claim. `ReportView` takes a `documentTitle` prop instead, and
  each nesting site names one owner.
- **The wide list and history tables overflowed their page** (#332). `ListTable`
  solves its minimum width rather than summing it — a percentage column takes
  its share of whatever the table ends up being, so the minimum is
  `pixelTotal / (1 - percentSum)` and stacking percentages divides every other
  column by a smaller number. No list or history column carries a percentage
  now; Name, Comment and Permissions absorb the slack and everything else is
  sized to its content, and the workflows list gains the responsive `hideBelow`
  tiers it never had. Measured minimum against the space available at each
  breakpoint: the workflows list 1656px → 1338px at `xl` (1489 available),
  `WorkflowHistory` 2264 → 1058, `RoleHistory` 2075 → 858,
  `ScheduledChatHistory` 1465 → 898 at `lg` and 588 → 468 at `sm`,
  `ReportHistory` 1186 → 738, `ToolsetHistory` 1038 → 738.
- **The chat details pane stopped following streamed output** (#330). It
  compared against a position measured after the content grew, which read a
  large chunk of new output as the reader having scrolled away; it now follows
  from the position recorded on scroll.
- **A row menu's label was repeated by its cell's hover tooltip and joined the
  row's search text** (#330) — `ListTable` derives both from cell text, and
  `getNodeTextContent` reads a `label` prop. A column whose cells are controls
  declares `textual: false`.
- **The skill editor's tool chooser pushed its dialog sideways** (#332): a tool
  declaration is one unbroken token that nothing in the label chain could shrink
  or break. The "Choose tools" button also takes the `BuildIcon` that Toolsets
  already uses for tools, and the model profile dialog's Economy column no
  longer drifts out of line with the Base column beside it — two grid items in
  one row, with three rows against four and `align-content` defaulting to
  stretch.

### Documentation

- New [frontend state decision log](docs/root/dev/decisions/frontend-state.md)
  (`UI`), recording `StrictMode`, the `set-state-in-effect` rule and the four
  shapes that replace copying an input into state (#329).
- `chat.md` documents the external input cards and the model profiles list and
  history; `external-mcp.md` gains the in-chat input request reference — the
  two opt-ins, the form and URL limits, what happens to submitted values, and
  the local fixtures; `mcp-toolsets.md` documents the denial budget and owner
  recovery; `quickstart.md` covers the local collector and disabling external
  MCP (#320, #324, #330).

### Upgrade notes {#upgrade-notes-550}

One additive schema migration (`0014`); no removed settings, and every new
capability is off by default.

1. **In-chat input requests are opt-in twice.** Set
   `MCP_EXTERNAL_ELICITATION_ENABLED=true` on the web service *and*
   `seizu-temporal-worker`, then opt each proxy into
   `"elicitation": {"form": true, "url": true}`. URL requests additionally need
   `user_authorization` with a `reauthorize_url` on the same origin as the
   requested browser URL. Read the data-flow note before enabling forms:
   submitted values are not redacted from tool results.
2. **Denials are now budgeted rather than sticky.** An identical denied action
   gets one extra prompt and a session's sixth live denial is refused with
   `confirmation_denial_limit`. Set `ACTION_CONFIRMATION_DENIAL_RETRIES=0` to
   keep a single prompt per action; the budget window is the existing
   `ACTION_CONFIRMATION_TTL_SECONDS`.
3. If you build the frontend outside CI, note that `bun run build` now forces
   `NODE_ENV=production` — a bundle built inside the dev Compose service was
   carrying React's development runtime.

Full procedures: [Upgrading Seizu — 5.5.0](docs/root/install/upgrading.md#550).

## [5.4.0] - 2026-09-11

This release widens the agent's reach into third-party MCP servers and into its
own action confirmations, and makes chat traces good enough to compare two
revisions of a skill. Per-user external MCP gateway access lands as an
experimental capability, MCP clients can now approve mutating actions through
elicitation, tracing carries skill identity behind a new prompt opt-in, and
there is a Kubernetes install guide. Two additive schema migrations; one default
changes behavior (`MCP_CONFIRMATION_ELICITATION_MODE=url`). Nothing is removed.

### Added

- **Per-user access to external MCP gateways** (#309). A proxy definition can
  opt into `user_authorization`; Seizu then supplies the stored run owner's
  durable OIDC `(issuer, subject)` pair — never its local user id — over M2M
  bearer or trusted mesh authentication, or maps a non-empty IdP claim such as
  email into a target header, and the gateway resolves that identity to its own
  upstream grant. M2M `client_credentials` acquire and renew service tokens in
  process memory (`MCP_EXTERNAL_CLIENT_SECRET`); existing `token_env`
  configurations keep working. Owner-scoped connection status, including a failed
  discovery that hides a skill, is durable (migrations `0012`, `0013`) and shown
  on a new **Chat Connections** page (`/app/chat/connections`, gated by
  `chat:use`); the nav entry and page appear only when an enabled proxy opts in
  (#322). Recovery uses standard MCP URL elicitation bounded to the
  operator-configured account-page origin; detached runs never accept consent or
  replay the operation. **Per-user delegation and recovery are experimental**
  pending the end-to-end validation in
  [#312](https://github.com/mappedsky/seizu/issues/312); shared-token access is
  not covered by that designation. Rationale:
  [AGT-048](docs/root/dev/decisions/chat-agent.md),
  [AGT-049](docs/root/dev/decisions/chat-agent.md),
  [STO-013](docs/root/dev/decisions/report-store.md).
- **MCP clients can approve a mutating action through elicitation** (#313). A
  2026-07-28 client advertising form support receives an `InputRequiredResult`
  for a pending Seizu confirmation, keyed on the confirmation id and resolved
  against the existing caller/session/tool/target/argument scope; the
  elicitation action is the decision (accept approves, decline denies, cancel
  leaves it pending). `MCP_CONFIRMATION_ELICITATION_MODE` chooses between `url`
  (default, below), `form`, `permission` and `off`. Rationale:
  [AGT-050](docs/root/dev/decisions/chat-agent.md),
  [AGT-051](docs/root/dev/decisions/chat-agent.md).
- **Chat tracing identifies skills and separates prompts from results** (#308). A
  listed skill carries its stable id, display name and immutable revision into
  the tool spec and onto the step and its descendant spans, so runs from two
  revisions form comparable populations without exporting instructions.
  `TELEMETRY_RECORD_PROMPTS` (default off) is a new, more sensitive opt-in for
  system prompts, model inputs and rendered skill bodies; `TELEMETRY_CONTENT_MAX_CHARS`
  (default 20,000) bounds every content-bearing attribute. Rationale:
  [AGT-047](docs/root/dev/decisions/chat-agent.md).
- **A dedicated skill for report deletion** (#321). Under progressive disclosure
  the agent chooses from skill descriptions, and `reports__delete` was declared
  only by the create/update skill (where it exists for clone cleanup) — so an
  agent asked to delete a report found no such capability and answered that it
  had none, never loading a skill and never offering a confirmation. It now
  loads the delete skill, calls `reports__delete`, and the report is gone once
  the confirmation is approved.
- **A Kubernetes install guide** (#311) pointing at
  `mappedsky/mappedsky-helm-charts` as the authoritative chart reference:
  external dependencies the chart expects, the OCI install command, and a
  values-to-component map for the optional workers and features.

### Changed

- **`MCP_CONFIRMATION_ELICITATION_MODE` defaults to `url`** (#313). An MCP client
  that advertises elicitation support and calls a confirmation-gated tool is now
  sent to Seizu's own confirmation page, where the person decides signed in as
  themselves; the client's response never carries a decision, so a continuation
  claiming an approval nobody gave gets the pending confirmation back. `form`
  keeps the in-client dialog, `permission` picks `form` for callers holding
  `chat:bypass_permissions` and `url` for the rest, and `off` returns the payload
  as content. A client that cannot do the configured mode falls back to `off`
  behavior — the same content response it received before this release — never to
  the other mode. Rationale:
  [AGT-051](docs/root/dev/decisions/chat-agent.md).
- **Gunicorn keeps HTTP connections alive for five seconds** (#313). With
  keep-alive at `0`, Codex 0.153.4 received Seizu's legacy `initialize` response
  and then repeatedly failed to send `notifications/initialized` over a closed
  transport; a five-second interval lets a native Codex client complete
  initialization and list all tools. This is an HTTP connection-lifetime issue,
  not MCP protocol state. Rationale:
  [AGT-063](docs/root/dev/decisions/agt/agt-063.md) (keep-alive; numbered AGT-051 when
  released).
- **Skill tool dependencies are written in the one spelling that resolves**
  (#321). Agent Plugins made `mcp__seizu__<tool>` the only spelling a dependency
  resolves by ([AGT-042](docs/root/dev/decisions/chat-agent.md)); three writers
  inside Seizu kept emitting the bare internal name, which is then read as an
  unknown client built-in and dropped with nothing reported — so every skill
  projected from a legacy skillset, the skill-authoring skill included, rendered
  with no tools. One converter now qualifies `allowed-tools` everywhere (safe to
  apply twice), `parse_package` warns on the spellings it will not resolve, and
  the startup projection is reconciled so existing packages heal. This also lets
  `cve_response/dependency_provenance` declare the deps.dev MCP it always needed
  via `mcp.json`, and `seizu export` no longer rewrites an authored package as a
  lossy skillset. Rationale:
  [AGT-053](docs/root/dev/decisions/chat-agent.md).
- **`TELEMETRY_RECORD_CONTENT` no longer covers prompts** (#308). It now gates
  model results and tool input/output only; system prompts, model input messages
  and rendered skill bodies move behind `TELEMETRY_RECORD_PROMPTS`. Both remain
  off by default. A deployment that set `TELEMETRY_RECORD_CONTENT=true` to
  capture prompts must also set the new switch.
- The frontend consumes a generated typed OpenAPI client
  (`src/api/openapi.generated.ts`); the reports hooks now derive their types from
  it. CI gains mutation-testing and unit/critical-coverage gates (#307).
- **`httpx` 2.9.1 → 2.12.0** (#317) and **`httpcore` 2.9.1 → 2.10.0** (#316),
  transitive lock bumps opened by the CVE dependency-remediation workflow.

### Documentation

- Docs are served from the canonical `mappedsky.com/seizu` domain, and `make
  docs` now emits `sitemap.xml` + `robots.txt` and a `rel="canonical"` on every
  page via `sphinx-sitemap` (#310). Hardcoded doc links in `index.rst`, the
  README and `CONTRIBUTING.md` move off `mappedsky.github.io/seizu`.
- `external-mcp.md` documents per-user gateway access, the connection page and
  the modern-first negotiation; `mcp-toolsets.md` and `agent-plugins.md` gain the
  `allowed-tools` spelling rules; a known Codex 0.153.4 URL-elicitation
  incompatibility is recorded
  ([AGT-052](docs/root/dev/decisions/chat-agent.md)).

### Upgrade notes {#upgrade-notes-540}

Two additive schema migrations (`0012`, `0013`); no removed settings.

1. **MCP confirmations default to URL elicitation.** A client that advertises
   elicitation support now gets sent to Seizu's confirmation page instead of
   plain content when it calls a confirmation-gated tool. A client without
   elicitation support, and the browser chat UI, are unaffected. Set
   `MCP_CONFIRMATION_ELICITATION_MODE=form` or `off` to keep prior behavior for
   a trusted client, on both the web service and `seizu-temporal-worker`.
2. **Per-user external MCP gateway access is experimental** — read
   [AGT-048](docs/root/dev/decisions/chat-agent.md) before enabling
   `user_authorization` on a proxy in production; shared-token access is
   unaffected.
3. If `TELEMETRY_RECORD_CONTENT=true` is set to capture prompts, also set the
   new `TELEMETRY_RECORD_PROMPTS=true` — it now covers results and tool
   input/output only.

Full procedures: [Upgrading Seizu — 5.4.0](docs/root/install/upgrading.md#540).

## [5.3.0] - 2026-09-06

A single-change release fixing a regression introduced by 5.2.0. Deploy it
together with, or immediately after, 5.2.0.

### Fixed

- **Every identifier minted after the 5.2.0 UUIDv7 upgrade failed validation at
  the API edge** (#305). Chat and confirmation routes checked identifier shape
  with a digits-only pattern capped at 32 characters, written when
  `generate_report_id` returned Snowflake integers. Against the UUIDv7 strings it
  returns since #302, `PATCH` on a new session, turn admission, history, delete
  and every confirmation route answered `422`. `reporting/schema/ids.py` now
  carries one rule that every call site validates against, and it accepts both
  forms — no data migration rewrote the pre-UUID rows, so their numeric ids still
  address real records. Rationale:
  [STO-012](docs/root/dev/decisions/report-store.md).

## [5.2.0] - 2026-09-04

Server-generated identifiers move from Snowflake integers to UUIDv7. **Upgrade
straight through to 5.3.0**, which fixes an API-edge validation regression this
change introduced.

### Changed

- **Application identifiers are canonical UUIDv7 strings** (#302).
  `ReportStore.generate_id` no longer mints Snowflake integers. UUIDv7 keeps
  identifiers time-ordered without a per-replica machine id, and its canonical
  string crosses JSON/JavaScript boundaries without integer-precision loss.
  Persisted and API identifier fields were already strings, so existing decimal
  ids remain valid and nothing is rewritten. Rationale:
  [STO-012](docs/root/dev/decisions/report-store.md).

### Removed

- **`SNOWFLAKE_MACHINE_ID`** is no longer read (#302). It was the per-instance
  machine id for the Snowflake generator; UUIDv7 needs no such coordination.
  Leaving it set is harmless.

## [5.1.0] - 2026-09-03

A follow-up to 5.0 that finishes the model-profile surface: every runtime stage
can override a profile's model, a profile can supply chat's models without an
environment base model at all, and profiles seed and export as ordinary
configuration. Separately, the generic MCP graph query now inspects the plan it
had already paid for and refuses the shapes that hang a Neo4j transaction. The
install guide is reorganized around what an operator has to do, and the splash
page and its walkthroughs catch up with 5.0.

### Added

- **Model profiles seed and export as configuration** (#298). A top-level
  `model_profiles:` section declares profiles under a local lower_snake_case
  handle; `seizu seed` reconciles them against stored profiles by exact
  **name** — the value the API's uniqueness constraint already protects — and
  `seizu export` emits them, reusing an existing local key where the name
  matches. Profile ids are generated by the server, so exporting one would make
  a configuration deployment-specific. The section runs before every other
  seeded resource, and the declared default is written before the non-default
  profiles: changing *away* from the current default first is refused by the
  store's exactly-one-enabled-default invariant, while writing the target first
  transfers that role with no invalid intermediate state. Nothing is seeded by
  default, and seeding never deletes a profile. Rationale:
  [AGT-046](docs/root/dev/decisions/chat-agent.md).
- **Every runtime stage can override a profile's model** (#297). `router` and
  `verifier` join `planner`, `worker`, `worker_summary`, `sandbox_subagent` and
  `synthesizer` as overridable stages, and both appear in the Model Profiles
  editor; previously the two resolved from deployment settings only.
  `CHAT_LLM_WORKER_SUMMARY_MODEL` gives the worker-summary pass its own
  deployment setting, matching the profile stage that already existed.
- **An enabled default model profile can stand in for `CHAT_LLM_MODEL`**
  (#297). A profile carries a complete model snapshot, so a deployment that
  configures chat entirely through profiles no longer needs a placeholder
  environment model. Startup validates the primary, economy and stage-override
  model ids of every enabled profile, along with `CHAT_LLM_ROUTER_MODEL`,
  `CHAT_LLM_WORKER_SUMMARY_MODEL` and `SANDBOX_LLM_MODEL`, which the check had
  not covered. `CHAT_LLM_MODEL` is still required when a real provider is
  selected and no enabled default profile exists, and it remains the fallback
  wherever no profile is active. The Temporal worker now runs the same
  validation after initializing the report store, so a bad model id fails the
  worker at startup rather than on the first turn it runs.
- The system prompt's provider-specific note keys off the *resolved* stage
  model rather than `CHAT_LLM_MODEL` (#297). With `CHAT_LLM_PROVIDER=litellm`
  and a per-stage or per-profile model, the old signal named the wrong family —
  or none.

### Changed

- **`graph__query` refuses a risky execution plan instead of running it**
  (#299). The tool is rejected when Neo4j reports a performance notification,
  or when a non-index scan participates in a plan whose largest cardinality
  estimate exceeds `MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS` (100,000).
  The rejection carries the full plan, the estimate and the scan operators, so
  the caller can rewrite the Cypher without a separate `graph__explain` round
  trip. A bounded scan below the threshold still runs: a label scan capped at
  ten rows and a targeted five-hop path estimated at 2,967 rows both complete,
  while the shape this guard exists for estimated 265,885 rows and repeatedly
  hit the 30-second transaction timeout — the word `Scan` alone does not
  predict cost. Notifications alone were not enough either; the planner emitted
  none for that timed-out shape, an all-node scan, a function-wrapped indexed
  predicate, variable-length paths, or a Cartesian product. Set
  `MCP_GRAPH_QUERY_REJECT_UNINDEXED=false` to restore the previous behavior, or
  the row threshold to `0` to reject every non-index scan. **This applies only
  to the generic MCP query tool** — REST queries and authored Cypher-backed
  toolset tools are unchanged. Rationale:
  [QV-005](docs/root/dev/decisions/query-validation.md).
- **The validation `EXPLAIN` is now the only planning pass** (#299).
  `ValidationResult` retains the plan and its performance notifications;
  `graph__explain` returns that plan rather than planning again, and
  `graph__query` inspects it. An agent that called `graph__explain` and then
  `graph__query` previously planned the query three times; the guard and its
  diagnostic response now cost no additional database call.
- **A model profile's primary model is a base, not an `assistant` stage
  override** (#297). Direct assistant calls use the profile's primary model and
  every runtime stage inherits it unless overridden, so the separate
  `assistant` stage is gone from the profile editor and from validation. An
  `assistant` entry stored by 5.0.0 is dropped when the profile is read; the
  primary model governs those calls instead. Re-check any profile that set one.

### Fixed

- **A table too narrow for its columns squeezed the width-less ones to nothing**
  (#295). Chrome ignores `min-width` on cells under `table-layout: fixed`, so
  Agent Plugins rendered Name and Slug at 51px and Workflows rendered Trigger
  and Pipeline at zero. `ListTable` reserves the minimum on the table itself and
  lets the container scroll; percentage widths make that a solve rather than a
  sum, since a column asking for 24% takes 24% of whatever the table becomes.
- **The v5.0.0 server package failed to publish to PyPI** (#293). hatchling
  1.32.0 stamps `Metadata-Version: 2.5`, and the pinned `gh-action-pypi-publish`
  bundled `packaging==25.0`, which does not list 2.5 as valid — so twine's
  pre-upload check rejected a distribution PyPI itself accepts. The action moves
  to v1.14.2 (`twine==7.0.0` / `packaging==26.2`) for both packages.

### Documentation

- **The install guide is reorganized around what an operator has to do** (#295).
  `temporal-workflows.md` is split three ways — `workflows.md` (using them, now
  holding every Temporal and workflow setting in one table, where the two
  documents previously each omitted settings the other had),
  `built-in-workflows.md` (the runtime and AI workflow types) and
  `cve-remediation.md` (remediation, the only part needing GitHub tokens and
  credential isolation). `mcp-skillsets.md` and `scheduled-queries.md` are
  removed as superseded by `agent-plugins.md` and `workflows.md`; the
  compatibility aliases outlive those pages, so the [upgrade
  notes](docs/root/install/upgrading.md) now carry what those readers need.
  The quickstart can enable chat, the sandbox, workflows and external MCP;
  `sandbox.md` leads with enabling the thing rather than with its backend
  protocol; `mcp-toolsets.md` documents the built-in groups its table had never
  listed and tools reached through an external proxy.
- Two examples were wrong rather than merely stale (#295). The Seizu extension
  example in `agent-plugins.md` declared `skillsetId`, `skillId` and `enabled`,
  which the extension models forbid, so a package copying it was refused on
  install on all three counts; and `external-mcp.md` omitted the deps.dev proxy
  the Compose profile has always run, which three bundled skills declare tools
  from — and a skill whose declared tools are missing is dropped from the
  listing rather than failing, so they would have quietly disappeared.
- **The splash page describes the product as it is now** (#292). Two new
  sections cover the agent (durable Temporal turns, distributed plan steps and
  `map_over` fan-out, cost budgeting, OTLP tracing, plugin-loaded skills) and
  workflows (the stage model, `cartography_sync`,
  `cve_dependency_remediation`, `agent_chat`, scheduled chats); the feature grid
  goes from six cells to twelve, adding Spaces, AI Agent, Agent Plugins,
  Sandbox, External MCP, Model Profiles, Workflows and Scheduled Chats.
- **The walkthrough carousel is re-recorded against the current UI** (#295).
  Every clip showed a sidebar that no longer exists, and the old tooling capped
  a recording at 50 frames, so each played as a ~0.7 fps slideshow. Seven clips
  at 10 fps, 24.1 MB against the previous ~31 MB across five, with Workflows and
  Chat added and skillsets replaced by the Agent Plugins editor.
  `scripts/walkthroughs/` replaces the old browser-extension recipe with a
  dependency-free harness driving Chrome over the DevTools Protocol.

### Upgrade notes {#upgrade-notes-510}

No schema migrations and no removed settings. Two behaviors change by default:

1. **`graph__query` may now reject a query it used to run.** Watch MCP clients
   and chat turns for `query_plan_rejected` after deploying. Raise
   `MCP_GRAPH_QUERY_UNINDEXED_MAX_ESTIMATED_ROWS` above 100,000 if your graph
   plans legitimately large, or set `MCP_GRAPH_QUERY_REJECT_UNINDEXED=false` to
   restore 5.0.0 behavior. Both must be set on the web service and the Temporal
   worker.
2. **Re-check any model profile that set an `assistant` stage override**; it is
   dropped on read and the profile's primary model governs those calls. Nothing
   fails, but the model in effect may change.
3. Optionally drop `CHAT_LLM_MODEL` if an enabled default profile supplies every
   stage — and note that the Temporal worker now validates model ids at startup,
   so a worker configured with a model LiteLLM cannot resolve will refuse to
   start rather than failing its first turn.

Full procedures: [Upgrading Seizu — 5.1.0](docs/root/install/upgrading.md#510).

## [5.0.0] - 2026-08-27

The headline of this release is that **the chat agent becomes durable
infrastructure**. A turn is no longer an HTTP request: it is admitted, executed
by a Temporal workflow, and streamed from an append-only event log, so a reload,
a dropped connection or a web restart no longer destroys minutes of work. An
orchestrated turn's independent plan steps are distributed across the worker
fleet; a step may fan out over items an earlier step *discovered* rather than
only over items the request named; and what a run may spend is budgeted in
**dollars**, with what each call may spend derived from the model rather than
from a constant. Every turn, batch, step, model call and tool call can be traced
over OTLP.

Around that: **Agent Plugins 1.0** becomes the canonical skill surface,
**Spaces** group reports, **external MCP proxies** give the agent identity-aware
access to third-party MCP servers, **model profiles** move model and reasoning
choice into the database and into the composer, and **PostgreSQL is the only
supported store**.

This release has hard deployment edges — chat now requires Temporal, the chat
streaming API is replaced, the DynamoDB backends are gone, and several budget
settings changed meaning. Read [Breaking changes](#breaking-changes-500) and
[Upgrade notes](#upgrade-notes-500) before deploying.

### ⚠️ Breaking changes {#breaking-changes-500}

- **PostgreSQL is now required for application storage and LangGraph chat
  checkpoints** (#269, #270). The DynamoDB report store, DynamoDB checkpoint
  saver, checkpoint S3/MinIO offload, backend selectors, and local
  DynamoDB/MinIO services are removed. PostgreSQL and the independently named
  checkpoint database now start in the default Compose stack. Remove
  `REPORT_STORE_BACKEND`, `CHAT_CHECKPOINT_BACKEND`, `DYNAMODB_*`, and removed
  checkpoint table/offload settings; startup rejects them before touching the
  target databases. Existing PostgreSQL application databases continue through
  Alembic. Operators migrating from DynamoDB must export and back up before the
  cutover; DynamoDB checkpoint history is not migrated. The deployment order,
  data limitations, backup, and rollback boundary are documented under
  [Migrating from DynamoDB to PostgreSQL](docs/root/install/upgrading.md#migrating-from-dynamodb-to-postgresql).
  Rationale: [STO-005](docs/root/dev/decisions/report-store.md).

- **Interactive chat now requires a reachable Temporal server, and the chat
  streaming API is replaced** (#254, #267). `POST /api/v1/chat/stream` and
  `GET /api/v1/chat/stream/{thread_id}` are gone. Sending is now admit-then-
  attach: `POST /api/v1/chat/threads/{thread_id}/turns` reserves the thread and
  returns a turn id under a required idempotency key,
  `GET /api/v1/chat/turns/{turn_id}/stream` tails that turn's event log, and
  `POST /api/v1/chat/turns/{turn_id}/cancel` stops it.
  `GET /api/v1/chat/threads/{thread_id}/turns/active` resolves a thread to its
  running turn after a reload. Any client speaking the old endpoint must be
  updated. `CHAT_ENABLED` therefore now implies Temporal, reversing what the
  docs previously said, and the web service and the Temporal worker must both
  receive the chat configuration. Rationale:
  [AGT-008](docs/root/dev/decisions/chat-agent.md).

- **Scheduled chats now require Temporal.** The `seizu-scheduled-chats` worker
  (`python -m reporting.scheduled_chats`), its Compose service, and its
  `seizu-scheduled-chats` console script are removed; the
  `seizu-temporal-worker` service now reconciles and runs scheduled chats
  alongside workflows. Deployments running chat without a Temporal server must
  stand one up, and must give the temporal worker the chat configuration
  (`CHAT_ENABLED`, `CHAT_SCHEDULES_ENABLED`, `CHAT_SCHEDULE_TIMEOUT_SECONDS`,
  `CHAT_LLM_*`, `CHAT_CHECKPOINT_*`).
- **`CHAT_SCHEDULES_POLL_SECONDS` is removed.** There is no polling loop left to
  tune; reconciliation cadence is `WORKFLOW_RECONCILE_SECONDS` and watch-scan
  polling is `WORKFLOW_WATCH_POLL_SECONDS`, both shared with workflows.

- **Chat context is budgeted in tokens, so `CHAT_LLM_CONTEXT_MAX_CHARS` is
  replaced by `CHAT_LLM_CONTEXT_MAX_TOKENS`** (default 40,000). A character cap
  is the wrong unit for the job — structured tool output tokenizes about a third
  worse than prose — and nothing read the model's own window. The old variable is
  no longer read; set the new one. Rationale:
  [CTX-002](docs/root/dev/decisions/chat-context.md).

- **Run and per-call limits are derived by default, and a run is now bounded in
  cost.** `CHAT_RUN_COST_BUDGET_USD` defaults to **$2.00** (was `0`, unlimited)
  and is the runaway guard an operator tunes. `CHAT_LLM_MAX_TOKENS` (was 4096),
  `CHAT_ORCHESTRATOR_PLANNER_MAX_TOKENS`, `CHAT_RUN_TOKEN_BUDGET` (was 120,000)
  and `CHAT_RUN_MAX_LLM_CALLS` (was 64) all default to `0` = derive. A fixed
  number was wrong in both directions on every one of them: models report output
  ceilings from 16,384 to 393,216, a token backstop calibrated for a cheap model
  is five times too loose on a frontier one, and a fixed call count bounds plan
  size rather than spend. Pin any of them explicitly if you were relying on the
  old value. Rationale: [AGT-019](docs/root/dev/decisions/chat-agent.md),
  [AGT-022](docs/root/dev/decisions/chat-agent.md),
  [AGT-024](docs/root/dev/decisions/chat-agent.md).

- **MCP tool results are now bounded, and a truncated result changes shape**
  (#247). `MCP_TOOL_RESULT_MAX_ROWS` (50,000) and `MCP_TOOL_RESULT_MAX_BYTES`
  (25 MB) apply to every built-in and user-defined tool, sized far above what a
  chat turn permits — an external client is not a model context. A result that
  fits is returned exactly as before; one that is cut gains a truncation
  envelope naming `returned`, the bounds that shaped it, and
  `total_rows_at_least` where the total is unknown. A user-defined tool that
  returned a bare list returns an object in that case. Previously nothing
  bounded these calls at all, and a broad query could exhaust worker memory.

- **`SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS` is removed in favour of
  `SANDBOX_AGENT_CREDENTIAL_PROXY_REQUIREMENTS_FILE`** (#256). A requirement
  string beside a lock file is a second source of truth that can disagree with
  it, and did. Everything the credential proxy installs is now hash-pinned by
  construction; the setting chooses *which* lock. Deployments using
  `SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE` must re-run
  `make build_proxy_template` — a template is now used **as built** and a run
  installs nothing over it. Rationale:
  [WF-008](docs/root/dev/decisions/workflows.md).

- **The plugin permission aliases are one-directional** (#285). `plugins:read`
  / `plugins:write` / `plugins:delete` imply the legacy `skillsets:X` +
  `skills:X`, but the reverse now requires **both** legacy permissions — a
  user-defined role scoped to writing skills was silently expanding to
  `plugins:write`, which grants package installation. Re-check any user-defined
  role that grants one legacy permission and not the other.

### Added

- **Agent Plugins 1.0** (#285) — Agent Plugins packages are the canonical skill
  surface; skillsets and skills remain compatibility aliases for one release. A
  package is `plugin.json` (with Seizu's settings under the
  `com.mappedsky.seizu` extension), optional `mcp.json`, and
  `skills/<name>/SKILL.md` plus `references/`, `scripts/` and `assets/`. Storage
  is immutable revisions over content-addressed blobs, so an unchanged file is
  carried by digest rather than re-uploaded. Editing is staged in the browser
  and published atomically through `POST /api/v1/plugins/{id}/publish`, where a
  required `base_revision` makes a stale publish a `409` rather than a silent
  revert. `resources/list` catalogues one resource per enabled skill with its
  resolved dependencies, and `prompts/get` returns the packaged SKILL.md body
  verbatim followed by a rendered Inputs block, so a package is portable to a
  consumer without Seizu's parameter extension. A skill's `allowed-tools` is a
  **dependency declaration, not a grant**: an entry Seizu recognizes must exist
  in the caller's RBAC-filtered inventory or the skill is unavailable. Skills
  that ship `scripts/` run them only through `sandbox__run_script`. Permissions
  `plugins:read` (Viewer) / `plugins:write` / `plugins:delete` (Admin), a
  `plugins` MCP builtin group, `/app/plugins` with a staged editor and version
  history, and migration `0009_agent_plugins`. Docs:
  `docs/root/install/agent-plugins.md`. Rationale:
  [STO-006](docs/root/dev/decisions/report-store.md),
  [STO-010](docs/root/dev/decisions/report-store.md),
  [AGT-061](docs/root/dev/decisions/agt/agt-061.md),
  [AGT-062](docs/root/dev/decisions/agt/agt-062.md) (numbered AGT-036 and AGT-037 when
  released),
  [SBX-017](docs/root/dev/decisions/sandbox.md),
  [SBX-018](docs/root/dev/decisions/sandbox.md).

- **Model profiles** (#290) — admins manage chat model configuration in the
  database instead of only in the environment, from **Model Profiles** in the
  sidebar. A profile names a primary model and default reasoning level, an
  economy fallback, optional per-stage model and reasoning overrides, the
  reasoning levels users may pick from, and a per-run USD cost cap; each save is
  a version. Users with `chat:use` choose a profile and a reasoning level in the
  chat composer. The first admitted turn locks the conversation to that profile
  while the level stays changeable between turns, and the fully resolved choice
  is captured at admission, so editing a profile never alters a running turn. A
  profile's cost cap is bounded by `CHAT_RUN_COST_BUDGET_USD` — the lower value
  applies, and the page warns when a profile asks for more. Until an admin
  creates one, chat uses the `CHAT_LLM_*` settings exactly as before; the router
  and verifier always use their environment-configured models. New permissions
  `model_profiles:read` / `:write` / `:delete` (Admin), routes under
  `/api/v1/model-profiles` plus `/api/v1/chat/model-profiles`, and migrations
  `0010_model_profiles`, `0011_model_profile_reasoning`.

- **Durable, resumable chat turns** (#254, #267) — a turn is admitted, run by
  the `seizu_chat_turn` workflow, and delivered from an append-only log of
  already-rendered stream parts, so live delivery and replay are byte-identical.
  Closing the tab, reloading, losing the connection or restarting the web
  process no longer ends a turn: a reader reattaches from its cursor, or replays
  the whole turn if it has nothing to resume into. One running turn per thread is
  enforced by the store, `maximum_attempts=1` keeps an expensive non-idempotent
  turn from being billed twice, and identity is rebuilt worker-side and
  intersected with the permission cap stored at admission. Settings:
  `CHAT_TURN_TIMEOUT_SECONDS`, `CHAT_TURN_RETENTION_SECONDS`,
  `CHAT_TURN_STREAM_LATENCY_MS`; migrations `0007_chat_turn_events`,
  `0008_chat_turn_payloads`. Rationale:
  [AGT-008](docs/root/dev/decisions/chat-agent.md).

- **Distributed plan steps** (#277) — an orchestrated interactive turn hands
  each batch of independent steps to a `seizu_chat_step_fanout` workflow that
  schedules one activity per step, so steps are placed across the fleet and time
  out, fail, and are cancelled independently. Routing, planning, verification and
  synthesis stay sequential in one activity. Each step gets a pre-allocated,
  disjoint budget grant; oversized step results spill to `chat_turn_payloads`
  rather than travelling through Temporal history; workers attach to the
  conversation's sandbox without owning it. Headless runs are never distributed.
  Settings: `CHAT_ORCHESTRATOR_DISTRIBUTED_ENABLED`,
  `CHAT_ORCHESTRATOR_DISTRIBUTED_MIN_STEPS`,
  `CHAT_ORCHESTRATOR_DISTRIBUTED_STEP_TIMEOUT_SECONDS`,
  `CHAT_ORCHESTRATOR_DISTRIBUTED_INLINE_MAX_BYTES`,
  `TEMPORAL_MAX_CONCURRENT_ACTIVITIES`. Rationale:
  [AGT-018](docs/root/dev/decisions/chat-agent.md),
  [SBX-015](docs/root/dev/decisions/sandbox.md).

- **A step can fan out over what an earlier step discovered** (#280, #282). A
  plan is written before anything runs, so the planner could previously only
  parallelise over items the request itself enumerated: "find the four
  highest-severity CVEs, then investigate each" correctly planned one step, which
  then looped internally where nothing could parallelise it. A planned step may
  now set `map_over` to a dependency; when that dependency passes, the dispatcher
  extracts its items and replaces the step with one child per item. Children are
  ordinary steps, so the ready set, the fan-out, budgets and retries carry them
  unchanged, and a `map_over` whose source is itself expanded chains 1:1 so the
  second stage pipelines against the first. Bounded by
  `CHAT_ORCHESTRATOR_MAX_EXPANSION` (8), with the cut reported in `run_errors`.
  Rationale: [AGT-023](docs/root/dev/decisions/chat-agent.md).

- **OpenTelemetry tracing** (#283, #284) — spans for the turn, each dispatch
  batch, each plan step, each expansion, every model call (including the sandbox
  sub-agent's) and every tool call, carrying the tokens, cost, cache reads,
  reasoning tokens, applied reasoning effort, stop reason and an `outcome` of
  `ok`/`error`/block-reason the run already computes. A turn spans three
  processes, so the Temporal interceptor on client and worker is what makes the
  spans one tree. Off unless `TELEMETRY_OTLP_ENDPOINT` is set; any collector
  works and LangSmith is one of them. Content — prompts, results, tool output and
  exception messages — is excluded unless `TELEMETRY_RECORD_CONTENT` is set.
  A `tracing` Compose profile writes spans to `.compose/otel/spans.jsonl` for
  local analysis. Settings: `TELEMETRY_ENABLED`, `TELEMETRY_OTLP_ENDPOINT`,
  `TELEMETRY_OTLP_HEADERS`, `TELEMETRY_SERVICE_NAME`,
  `TELEMETRY_RECORD_CONTENT`. Rationale:
  [AGT-026](docs/root/dev/decisions/chat-agent.md),
  [AGT-028](docs/root/dev/decisions/chat-agent.md),
  [AGT-029](docs/root/dev/decisions/chat-agent.md).

- **External MCP proxies** (#273, #284) — the chat agent can reach third-party
  MCP servers through operator-run proxies. Tools are discovered dynamically,
  namespaced `ext__<proxy>__<tool>`, and deliberately not re-exported from
  Seizu's own MCP endpoint. Each discovery or call builds a transport whose
  headers are derived for exactly one user, and discovery is memoized per turn
  and optionally cached across turns (`MCP_EXTERNAL_DISCOVERY_TTL_SECONDS`),
  keyed on the user because a listing is what that delegated identity may see.
  Confirmation is decided per tool: the local
  `MCP_EXTERNAL_CONFIRMATION_REQUIRED_TOOLS` list, then MCP tool annotations,
  then the proxy's `require_confirmation` fallback. A rate-limited refusal is
  retried after the delay the refusal itself names, bounded by
  `MCP_EXTERNAL_RATE_LIMIT_*`. `/app/toolsets` shows configured proxies and
  per-user discovery results as read-only synthetic toolsets. The dev stack ships
  an `external-mcp` profile (a GitHub PAT adapter and a deps.dev
  package-metadata server) and a separate `external-mcp-oauth` profile for
  exercising the RFC 9728 challenge path deliberately. Docs:
  `docs/root/install/external-mcp.md`.
  Rationale: [AGT-010](docs/root/dev/decisions/chat-agent.md),
  [AGT-038](docs/root/dev/decisions/chat-agent.md).

- **Session reaping** — chat sessions nobody has come back to can be retired
  automatically, and the suspended sandbox each one holds goes with it. **Off by
  default** (`CHAT_SESSION_REAP_ENABLED=false`), because it deletes chat
  history: set `CHAT_SESSION_REAP_IDLE_SECONDS` (default 30 days, measured from
  the session's last update) to your retention policy *before* enabling it, as
  the first sweep collects everything already past the threshold. A second pass
  collects orphan sandboxes — suspended sandboxes whose thread no longer has a
  session — which is what finally reclaims the ones a failed delete or a lost
  checkpoint left behind.

  The sweep runs as a Temporal Schedule (`seizu-session-reap`, fixed workflow id,
  `SKIP` overlap) on `seizu-temporal-worker`, so a deployment without that worker
  does not reap. A session in use is never retired: retirement takes a claim
  conditioned on the timestamp it observed, and a turn starting in the same
  moment either wins or is refused. Set `SEIZU_DEPLOYMENT_ID` when the sandbox
  credentials are shared with another Seizu installation — it is written into
  every sandbox's metadata and is the only ownership claim the sweep acts on.
  Settings: `CHAT_SESSION_REAP_ENABLED`, `CHAT_SESSION_REAP_IDLE_SECONDS`,
  `CHAT_SESSION_REAP_INTERVAL_SECONDS`, `SANDBOX_REAP_UNTAGGED`,
  `SEIZU_DEPLOYMENT_ID` (migration `0006_chat_session_retirement`). Rationale:
  [SBX-011](docs/root/dev/decisions/sandbox.md).

- **Spaces** — group reports into named spaces, with optional sub-spaces for
  organizing within a space. A **Spaces** entry in the sidebar lists them; the
  space detail page has a sidebar listing the space's reports, ungrouped first
  and then grouped by sub-space, and renders whichever report is pinned as the
  space's overview. Reports are filed via **Move to space…** on the Reports list
  or inside a report; a report filed in a space is public, so publish a draft
  before filing it and remove a report from its space before unpublishing it.
  The rule is enforced by the store itself (a create-time check and a
  transactional row lock), so it holds under concurrent requests.
  In chat, `reports__create` now requires confirmation when the new report would
  land in a space, and `reports__clone` always does — publishing is a visible
  change, unlike the private draft those tools normally produce.
  Spaces are unversioned and globally visible; report-level visibility still
  governs what appears inside one. Deleting a space is blocked while it holds
  reports; its sub-spaces are deleted with it and no report ever is.
  Permissions: `spaces:read` (Viewer), `spaces:write` / `spaces:delete`
  (Editor). New endpoints under `/api/v1/spaces`, plus
  `PUT /api/v1/reports/<id>/space`; new `seizu spaces list` / `seizu spaces show`
  CLI commands; migration `0005_spaces`. Docs: `docs/root/install/spaces.md`.
  Rationale: [SPC](docs/root/dev/decisions/spaces.md).
- **A `spaces` MCP builtin group** (#244) mirroring the routes one-for-one — no
  `*_versions` tools, since spaces are flat — calling the same shared helpers as
  REST so the two cannot diverge. Every mutating tool in the group is
  confirmation-gated with no exception. Filing a report is
  `spaces__set_report_space`, in the `spaces` group but keeping the route's
  `reports:write` permission.
- **Spaces round-trip through YAML seed/export** (#244): a top-level `spaces:`
  section plus `Report.space` / `Report.subspace`. Spaces and sub-spaces are
  matched by name, the three cross-references are validated at load so a typo
  fails before any write, and membership is applied after the version save and
  stripped from the stored config — restoring a version never relocates a report.
  An omitted `space` never unfiles a report, and seeding deletes nothing.
  `seizu export` emits all of it. Built-in toolsets are skipped on export.
- `ReportListItem` and `ReportVersion` now carry `space_id` and `subspace_id`.
  MCP consumers of `reports__list` and `reports__get` see these fields
  automatically.
- **`agent_chat` workflow activity** — the general-purpose AI activity. You
  supply the prompt; it runs a headless agent session as the workflow's creator
  and publishes the session summary as a named output later stages can consume.
  Its input reference is optional, and referenced rows are passed to the agent
  as untrusted evidence rather than instructions. Config: `prompt`,
  `session_title`, `skill`, `timeout_minutes`, `max_rows`,
  `query_return_attribute`.
- Scheduled chats expose `schedule_sync_status`, `schedule_sync_error`, and
  `schedule_synced_at`, mirroring workflows (migration
  `0004_chat_schedule_sync_fields`).
- **Cross-turn sandbox and session memory** (#247, #252) — the conversation's
  sandbox is suspended rather than destroyed and resumed by id on the next turn
  (`SANDBOX_SESSION_PERSIST`, on by default; filesystem only, so untrusted
  processes do not outlive the turn), and a `SessionLedger` in the thread
  checkpoint carries what earlier turns established plus receipts for the files
  they left behind. Receipts render only for the sandbox they were written in, so
  a replacement sandbox stops advertising files that no longer exist. Settings:
  `CHAT_SESSION_MEMORY_*`, `CHAT_EPISODIC_*`, `SANDBOX_SESSION_TIMEOUT_SECONDS`.
  Rationale: [SBX-005](docs/root/dev/decisions/sandbox.md) – [SBX-008](docs/root/dev/decisions/sandbox.md).
- **Direct sandbox tools for the chat agent** (#284) — `sandbox__write_file`,
  `read_file`, `list_files` and `run_python` without spawning a sub-agent, for
  the one-round-trip case where a delegation would pay for a whole agent loop.
  They share `sandbox:delegate` and its confirmation reasoning, since delegate
  can already run arbitrary code in the same sandbox. A written file records a
  receipt, so data the outer agent primes is advertised to delegations that do
  not exist yet. `SANDBOX_DIRECT_TOOLS_ENABLED` turns them off without disabling
  delegation. Rationale: [SBX-016](docs/root/dev/decisions/sandbox.md).
- **Prompt caching** (#252) — volatile content is ordered last so the cached
  prefix is stable, and Anthropic's explicit `cache_control` breakpoints are
  emitted on the system prompt, the message before the session digest and the
  last message, for the outer loop and the sandbox sub-agent alike. Budgeting is
  cache-aware on commit but reserves the uncached price, because a cache hit is
  never guaranteed. `CHAT_LLM_PROMPT_CACHE_ENABLED`,
  `CHAT_LLM_PROMPT_CACHE_MIN_TOKENS`, and `CHAT_LLM_CACHE_DIAGNOSTICS` — which
  names the earliest divergence between one call and the previous call of the
  same kind, and the tokens behind it, on any provider. Rationale:
  [CTX-004](docs/root/dev/decisions/chat-context.md) – [CTX-007](docs/root/dev/decisions/chat-context.md).
- **Cross-turn history is compacted rather than truncated** (#252) — the oldest
  turns are condensed into one fenced block, deterministically and with no
  summarizing model call, cut back well past its trigger so it stays
  byte-identical for the many turns it takes to refill. `CHAT_LLM_HISTORY_COMPACTION`,
  `CHAT_LLM_HISTORY_COMPACTION_TARGET`, `CHAT_LLM_HISTORY_SUMMARY_MAX_TOKENS`.
  Rationale: [CTX-003](docs/root/dev/decisions/chat-context.md).
- **Chat turns are timestamped** (#248, #264). Turns are stamped when persisted,
  surfaced as `metadata.created_at` on `/chat/history` and in the UI: your own
  message reveals its time on hover, assistant turns show theirs beside the copy
  button, and sidebar sessions and scheduled-run transcripts show theirs too.
  Messages persisted before this change stay untimed rather than being back-dated.
- **Thinking streams into the details pane** (#289) — reasoning is emitted as a
  `detail` as it arrives and filed under the plan step that produced it, on a
  second channel so a stage that must not ship prose can still show its
  thinking. The pane keys step sections by `step_id`, since parallel steps
  interleave. Rationale: [AGT-044](docs/root/dev/decisions/chat-agent.md).
- **`/app/chat` is now a landing that asks for a question** (#289) instead of
  restoring the last conversation or minting an empty one, so the sidebar lists
  only conversations someone actually started. The bypass-confirmations toggle
  moves into the composer, where the message it applies to is.
- **The OIDC issuer fork is detected at startup** (#258, #265).
  `verify_issuer_consistency()` compares the discovery documents of
  `OIDC_AUTHORITY` and `OIDC_INTERNAL_AUTHORITY` and logs a mismatch at ERROR;
  `OIDC_REQUIRE_CONSISTENT_ISSUER` makes it a startup failure. When an IdP
  derives `iss` from the request host and is reached under two hostnames, one
  person becomes two user records and every owner-scoped surface diverges
  silently. `iss` is never normalized on the way to `get_or_create_user`.
  The install docs name the two deployment shapes that keep one issuer.
  Rationale: [AUTH-001](docs/root/dev/decisions/authentication.md),
  [AUTH-002](docs/root/dev/decisions/authentication.md).
- **A hash-locked credential proxy, optionally prebuilt** (#250, #256). The
  proxy sandbox's whole dependency tree ships resolved and hash-locked in
  `reporting/services/sandbox_proxy_requirements.txt`
  (`make lock_proxy_requirements`, which probes a real sandbox for the python
  and architecture to target), installed with `pip --require-hashes`. A lock
  records the runtime it was resolved for and the install refuses a sandbox that
  does not match. `make build_proxy_template` bakes the same plan into an E2B
  template, which is then used as built. Remediation failures now name the phase
  they happened in, and a command timeout reports the bound that actually
  elapsed. Rationale: [WF-008](docs/root/dev/decisions/workflows.md).
- Per-area **decision logs** under `docs/root/dev/decisions/`, one per product
  area with a stable id per decision, so code and `AGENTS.MD` cite rather than
  restate. `AGENTS.MD` and the install docs shed the reasoning that had
  accumulated in them.
- Measurement tooling: `scripts/chat_harness.py` (multi-sample A/B over chat
  settings, `make chat_harness`), `scripts/plan_probe.py`,
  `scripts/budget_probe.py`, `scripts/reasoning_sweep.py`, and a network guard
  in the unit suite that fails any test opening a socket.
- New skills: `dependency_provenance` (what pulls a package in, by what
  constraint), and the CVE exploitability skill split into findings and
  reachability.

### Changed

- **The MCP server speaks the 2026-07-28 protocol revision** (#246, #259). Seizu
  now builds on the `mcp` 2.x SDK, which serves 2026-07-28 and every earlier
  revision from the same endpoint — clients negotiate the revision themselves,
  so existing MCP clients keep working unchanged and no configuration moves.
  The newer revision drops the initialize handshake and makes every request
  stand alone, which is what Seizu already assumed: nothing is kept between MCP
  requests and the caller is re-derived from the Bearer token each time.
  Tool arguments are still validated against each tool's advertised JSON Schema
  before a handler or confirmation resolver sees them — the SDK did this in 1.x
  and no longer does, so the check now lives in Seizu's shared MCP runtime and
  covers the chat agent too, which never had it. That schema is the single
  authority for user-defined tools as well: a value it accepts is accepted, so
  a client validating against `tools/list` cannot have a conforming call
  refused. In particular an integral float (`2.0`) for an integer parameter is
  normalized rather than rejected, while a numeric *string* (`"2"`) still is —
  the store's older parameter check accepted those and then passed the original
  string through to Cypher.
- `serverInfo.version` on the MCP endpoint is now empty rather than reporting the
  MCP SDK's own version (`1.28.1`), which the 1.x SDK substituted when no server
  version was set. It was never Seizu's version; there is no single product
  version to report yet.
- **MCP requests over 4 MiB are rejected with HTTP `413`.** The SDK enforces this
  at the transport, before the body is parsed, so an oversized call arrives as an
  HTTP error rather than a tool result. It bounds the whole JSON-RPC request, so
  in practice it caps tool *arguments* — a very large Cypher query sent to
  `graph__query`, say. Responses are unaffected and stay governed by
  `MCP_TOOL_RESULT_MAX_BYTES`.
- `MCP_ENABLED_BUILTINS` gains `plugins` and `spaces` in its default set.
- Scheduled chats run as durable **Temporal Schedules** instead of a 20-second
  polling loop that executed every schedule serially. Disabling a schedule now
  pauses its Schedule; a run that overruns its next firing causes that firing to
  be skipped rather than queued; runs are not retried.
- `POST /api/v1/chat/schedules/<id>/run` starts the run immediately instead of
  waiting for the next poll. The route, its permissions, and its response are
  unchanged.
- **What each LLM call may spend is derived from the model, not from a constant**
  (#276). A `ModelSpec` — model id, output ceiling, reasoning effort — is
  resolved once per call, with the ceiling taken as
  `min(CHAT_LLM_MAX_OUTPUT_TOKENS_CAP, the model's own maximum)` read from
  litellm. Reasoning effort is the one portable knob and is now **rendered per
  provider** (`reasoning_effort` for OpenAI and Gemini,
  `thinking.budget_tokens` for Anthropic, `extra_body` for DeepSeek), because
  LiteLLM's own mapping collapses every level to one value on the latter two.
  Effort keys on stage, not only on role, and is configurable per stage
  (`CHAT_LLM_*_REASONING_EFFORT`); the router defaults to `none` and the planner
  and synthesizer are graded `low`. Temperature is omitted where a model refuses
  it. Rationale: [AGT-019](docs/root/dev/decisions/chat-agent.md),
  [AGT-033](docs/root/dev/decisions/chat-agent.md).
- **A reservation is an authorization, not a prediction** (#281). A call's
  reserved output is sized from what its phase family has been observed to emit
  rather than from the model's ceiling, and in-flight overrun now *waits* for
  capacity instead of finalizing the run — contention throttles concurrency
  rather than ending the turn. Settings:
  `CHAT_BUDGET_OUTPUT_ESTIMATE_TOKENS`, `CHAT_BUDGET_OUTPUT_ESTIMATE_SAFETY`,
  `CHAT_BUDGET_CONTENTION_WAIT_SECONDS`. Rationale:
  [AGT-021](docs/root/dev/decisions/chat-agent.md).
- **Only the dimension that bounds a run is fair-shared between steps** (#282,
  #284). When cost is the budget, tokens keep only the batch-width bound and
  calls come out of the soft-limit calculation entirely: slicing a token
  backstop by schedule depth turned a 2M-token ceiling into 66k per step on a
  17-step expanded plan, and a run crossing the soft limit on call count alone
  was degraded to the economy model with 17.6% of its cost spent. A step that
  used its own share now reports `partial` rather than `budget_exhausted`.
  Rationale: [AGT-025](docs/root/dev/decisions/chat-agent.md),
  [AGT-030](docs/root/dev/decisions/chat-agent.md).
- **The plan is a validated DAG** (#279, #281). `depends_on` is the edge set, and
  the contract is stated in the planner's schema as well as its prompt: unique
  ids, no self-edges, no references outside the plan, no cycles, nothing left
  waiting on one. An invalid graph is replanned once, shown its own edges and the
  problems, and only then repaired. A step that can never run is failed with the
  dependency that stopped short instead of vanishing. Diagnostics reach
  `run_errors` and the plan detail. Rationale:
  [AGT-020](docs/root/dev/decisions/chat-agent.md).
- **The planner fans out only where the work diverges** (#284). It is told that
  the same call with a different argument is one step that fetches in bulk, and
  that `map_over` is for per-item investigation — paired with `map_reason`, which
  names what differs. A plan's terminal answer step is dropped, since the turn's
  answer is already written from every step's output. The planner's capability
  listing carries each skill's required tool names, which is what tells it
  whether a step can get what its success criteria demand. Rationale:
  [AGT-027](docs/root/dev/decisions/chat-agent.md),
  [AGT-034](docs/root/dev/decisions/chat-agent.md),
  [AGT-035](docs/root/dev/decisions/chat-agent.md).
- **A long agent run is allowed to finish, and never reports nothing when work
  was done** (#274). The per-step budget share becomes a convergence signal
  rather than a termination condition; useless work is detected as itself (a
  window of tool calls with nothing new in it, a rejection the step has already
  been given, a run of already-answered calls); a stopped step hands back what it
  established and a retry continues from it; and each of budget finalization, a
  retry, an empty summary pass and an empty synthesis now reports its state
  deterministically instead of replacing a step's result with a blank stub. A
  user-initiated stop is recorded as cancelled rather than failed. Rationale:
  [AGT-011](docs/root/dev/decisions/chat-agent.md) – [AGT-017](docs/root/dev/decisions/chat-agent.md),
  [SBX-012](docs/root/dev/decisions/sandbox.md) – [SBX-014](docs/root/dev/decisions/sandbox.md).
- **The sandbox sub-agent is bound a narrow tool set, and its discovery follows
  progressive disclosure** (#252). It gets the read-only graph core
  (`SANDBOX_CORE_TOOLS`, configurable and intersected with RBAC), plus what the
  conversation disclosed, plus what the delegating call named — instead of every
  chat-safe tool in the deployment, which was ~3,800 tokens of schema re-sent on
  every inner call. With disclosure on it reaches the rest through
  `find_seizu_skills` / `load_seizu_skill` and a `call_seizu_tool` limited to
  what a loaded skill declared. The tools a plan's skills declare are disclosed
  up front, bounded by `CHAT_LLM_DISCLOSE_SKILL_TOOLS_MAX_TOKENS`, so the tool
  list stops churning mid-turn and invalidating the cached prefix behind it.
  Rationale: [SBX-003](docs/root/dev/decisions/sandbox.md),
  [SBX-004](docs/root/dev/decisions/sandbox.md), [AGT-002](docs/root/dev/decisions/chat-agent.md).
- **One sandbox per conversation, shared by a turn's parallel steps** (#247,
  #252), where each delegation previously opened and destroyed its own — so the
  files an oversized result was written to did not survive the call that made
  them. Oversized tool results are written to a file under `/home/user` and
  replaced by a receipt carrying path, bytes, row count, columns and two sample
  rows; `preview_file` returns small files whole and shape only above
  `SANDBOX_PREVIEW_MAX_BYTES`. A delegation's answer is itself saved with a
  receipt, so a worker no longer re-runs the delegation to recover it.
- **The graph schema is fetched once** — memoized process-wide for
  `GRAPH_SCHEMA_CACHE_TTL_SECONDS` and single-flighted, and seeded to the shared
  sandbox before a distributed batch, since the steps of a batch start together
  and a receipt written by one reaches a sibling only after the batch returns.
  Rationale: [AGT-027](docs/root/dev/decisions/chat-agent.md).
- Chat context is fitted as a whole request — window minus system prompt, tool
  schemas, reply and a safety margin — rather than bounding only the
  conversation, and a provider overflow is retried once with the conversation
  halved instead of failing the turn. What is shed is condensed into a digest.
  Rationale: [CTX-002](docs/root/dev/decisions/chat-context.md).
- Context-feeding bounds are token budgets derived as a share of what a call can
  carry, rather than the character literals that dated to the first chat commit;
  the parallel ones share one budget so a single large result cannot crowd its
  siblings out of view (#288). The remaining character bounds are display bounds
  and are named as such.
- `CHAT_ORCHESTRATOR_MAX_PARALLEL` is 8 rather than 3, matching
  `CHAT_ORCHESTRATOR_MAX_EXPANSION`: a batch of four children ran as two
  sequential batches for no reason but the setting, and the reasoning for 3 was
  tied to a token budget that is no longer fair-shared by width.
- Seeding continues past a report whose owner is someone else. A refused
  visibility change is a skip with a reason, not a reason to abandon a run that
  deletes nothing — one such report used to stop toolsets, plugins, workflows and
  scheduled queries from being seeded at all.
- The dev stack reaches Authentik as `localhost:9000` from every side, through an
  in-process loopback forwarder started beside gunicorn, so one login produces
  one user record. `OIDC_INTERNAL_AUTHORITY` is gone from the dev compose file,
  and every IdP-specific value is overridable from `.env`.
- gunicorn's worker timeout is bound to `API_REQUEST_TIMEOUT` rather than left at
  gunicorn's unset 30-second default, and a turn's stream path is exempt from the
  request-timeout middleware while admitting and cancelling stay ordinary short
  requests.
- Internal: trigger semantics are shared by workflows and scheduled chats via
  `reporting/services/schedule_reconciler.py`; both headless agent surfaces go
  through `reporting/services/agent_run.py:run_agent_session()`; and a dependency
  change now requires `make build` rather than a `uv sync` that a
  `docker compose run --rm` container discards.

### Fixed

- **The planner silently produced a one-step plan** (#276). On a reasoning model
  thinking and the answer share one allowance, so the 4,096-token output cap did
  not shorten the planner's output, it removed it: every call returned
  `chars=0, finish_reason=length` and the node fell back to a single step
  carrying the user's whole request — identical in the stream, the checkpoint and
  the harness, and disabling the orchestrator's parallelism entirely. Measured
  0/3 usable plans before and 3/3 after.
- **Reasoning effort never reached the wire** (#276, #286). It was passed as a
  `ChatLiteLLM` constructor argument, which the class does not declare, so it was
  silently swallowed — including for the sandbox sub-agent, which built its model
  directly and made 87% of a delegating turn's calls on provider defaults by
  construction. Resolving the sub-agent through the shared model layer took it
  from 955 reasoning tokens and 11.2s per call to 422 and 7.4s.
- **Prompt-cache hits were billed at the uncached rate** (#252) — a measured
  DeepSeek call re-sending a 4,016-token prefix reported 3,968 of those tokens as
  cache reads and was charged 21.7x its real cost. Cache reads are now priced,
  recorded per phase, and reported on the outer loop's spans as well as the
  sub-agent's.
- **Sandbox sub-agent spend never reached the run budget** (#247). Its calls run
  outside the outer tool loop, so a turn reporting 37,535 tokens had made 2,001
  inner LLM-driven calls; every budget figure involving delegation understated
  the truth. Metering now happens at the single funnel every inner call passes,
  billed to its own phase.
- **`CHAT_TOOL_RESULT_MAX_ROWS` never applied to graph queries** (#247), which
  return `{"results": [...]}` rather than a top-level list — so the tools most
  likely to return thousands of rows were unbounded, predating this branch.
  Results are also streamed and bounded as they arrive rather than materialized
  in full first, which closes an authenticated worker-memory path.
- **The synthesizer lost each step's conclusion** (#284). Step output was cut at
  4,000 characters *from the front*, and a step's verdict is at its end. Both ends
  are kept now and the middle is dropped, weighted to the tail.
- **The step verifier could not see what the step was told or what it called**
  (#286): a skill's rendered inputs and each call's arguments are captured at the
  call and read back, so a step that ignored `max_cves: 8` and returned 17
  findings is no longer indistinguishable from one that honoured it. A rejection
  restated in different words is now recognised as the same rejection.
- **A sub-agent's array parameters were declared as strings** (#284), so a model
  told a parameter is a string passed a string and the call failed at the far
  end — 12 of one turn's 12 tool errors. Array and object types are now mapped
  properly.
- A non-zero shell exit (grep matching nothing) and a command outrunning the
  sandbox deadline no longer end a whole delegation; both are reported as output.
- A budget stop inside a delegation is reported as a stop, with the one sensible
  response available to the caller, rather than as "Sandbox task failed".
- A turn that resumed a sandbox no longer destroys it on failure, and a killed
  sandbox's id is cleared from the thread instead of being retried and advertised
  for the rest of the conversation.
- The transitive-dependency rule in the CVE reachability skill (#287): every
  transitively-installed package used to come back "not reachable" because the
  repository does not import it — urllib3 among them, which botocore calls on
  every request. "No direct import" is now the precondition for the question, not
  its answer, and settling it requires evidence about the intermediate.
- Package-dependency questions are answered from deps.dev through an external MCP
  proxy instead of from the model's memory of version history (#284). The graph
  records installed versions, not declared requirements, and the sandbox has no
  egress.
- ID-token and introspection issuers are compared exactly against the advertised
  discovery issuer, per OIDC Core 3.1.3.7. A trailing-slash difference was
  treated as one issuer while `get_or_create_user` stores `iss` verbatim and
  makes it two users (#265).
- `seizu export` no longer warns that space membership cannot round-trip — it
  now does (#244).
- Four auth route tests reached a real OIDC discovery endpoint, so they passed or
  failed according to the developer's `.env` rather than the code (#260).

### Security

- **Untrusted evidence is fenced everywhere it crosses into a prompt** (#247,
  #252): raw tool output, episodic recall, resumed partial results, dependency
  output passed to a dependent worker, verifier input and its retry guidance,
  step summaries in the synthesis context, recalled conversation, and the
  compacted history block — which flattens assistant turns into a *user* message
  and so put provider-controlled text in the role the model treats as
  instructions. Fitting a fenced block to a budget is measured rather than
  calculated, since escaping expands exactly the characters the fence
  neutralizes.
- Plugin permission aliases are one-directional, so a role scoped to writing
  skills cannot acquire package installation by renaming (#285). Rendering a
  skill never provisions a sandbox: package files are materialized only for a
  skill that ships scripts, only for a caller holding `sandbox:delegate`, and
  only into a sandbox the conversation already opened
  ([SBX-018](docs/root/dev/decisions/sandbox.md)). MCP endpoint aliases a remote server
  advertises are bounded and ignored entirely under the default
  `MCP_EXTERNAL_PLUGIN_URL_MATCH_MODE=none`, so an upstream cannot steer which
  proxy a plugin dependency binds to.
- Telemetry excludes content — prompts, results, tool output and exception
  messages — unless `TELEMETRY_RECORD_CONTENT` is set (#283).
- The credential proxy's dependency tree is fully hash-pinned, and moving it to
  LiteLLM 1.96.0 cleared 23 open Dependabot alerts across six packages in the
  sandbox that holds the real provider key (#261, #256).
- Four locked dependencies bumped for six open alerts: aiohttp 3.14.3
  (CVE-2026-69244, CVE-2026-69243, CVE-2026-59881), cryptography 50.0.0
  (CVE-2026-69247), h2 4.4.1 (CVE-2026-71554) and langgraph-checkpoint-postgres
  3.1.2 (CVE-2026-71433) (#262).
- Reservation leaks on cancellation, an orphaned sandbox on a close race, and an
  unsynchronized lazy sandbox open are fixed (#247, #252).

### Upgrade notes {#upgrade-notes-500}

1. **Stand up Temporal before upgrading if you run chat at all.** Interactive
   turns, scheduled chats and the session reaper all execute there, and
   `seizu-temporal-worker` needs the same chat, model, sandbox and external-MCP
   configuration the web service has.
2. **Update any client of the chat streaming API** to admit-then-attach; the old
   `/api/v1/chat/stream` routes are gone.
3. **Migrate off DynamoDB** following
   [Migrating from DynamoDB to PostgreSQL](docs/root/install/upgrading.md#migrating-from-dynamodb-to-postgresql).
   Startup refuses the removed settings, so an incomplete cutover fails before
   any write.
4. **Rename `CHAT_LLM_CONTEXT_MAX_CHARS` to `CHAT_LLM_CONTEXT_MAX_TOKENS`**, and
   review `CHAT_RUN_COST_BUDGET_USD` (now $2.00 by default),
   `CHAT_LLM_MAX_TOKENS`, `CHAT_RUN_TOKEN_BUDGET` and `CHAT_RUN_MAX_LLM_CALLS`
   (all now `0` = derive) against what your deployment was relying on.
5. **Re-lock and rebuild the credential proxy template** if you set
   `SANDBOX_AGENT_CREDENTIAL_PROXY_TEMPLATE`; a template is now used as built and
   nothing is installed over it.
6. Migrations `0004` through `0011` apply at startup under an advisory lock.
   Verify against both a fresh volume and an upgraded database.
7. Review user-defined roles that grant `skillsets:*` or `skills:*` without the
   other, and decide who should hold `plugins:write` and the new
   `model_profiles:*` permissions.

## [4.2.0] - 2026-07-25

### Fixed

- **Domain-level activity failures no longer show as completed in Temporal Runs**
  (#238). `DependencyRemediationResult`, `RepoChatResult` and
  `CartographyModuleResult` deliberately catch their own errors and return
  `status="failed"` rather than raising, so one bad item does not fail or retry a
  whole activity or duplicate side effects such as PRs — but Temporal then sees a
  normal return, and `_collect_activities` marked those rows "completed" even when
  the payload recorded a real failure (a git push 403 during dependency
  remediation, say). Only the workflow-level rollup showed
  `completed_with_errors`. Completed activity and child-workflow results are now
  decoded, and `status="failed"` with the domain error and output tail is
  reflected on that activity's own row.

## [4.1.0] - 2026-07-24

### Fixed

- **Workflow mutation was gated by ownership as well as by RBAC** (#235), so an
  admin holding `workflows:write` could not edit, run or delete a workflow
  created by someone else, and neither could they retarget a trigger workflow.
  Mutation is permission-only now, matching the intent.
- **A code-defined workflow's partial failure was masked as success** (#235). A
  `cve_dependency_remediation`, `cve_repo_report` or `cartography_sync` activity
  can finish without raising while its own result records a failure it
  deliberately did not retry — a failed remediation, a PR whose CI never went
  green, a failed cartography module. `normalize_code_workflow_output` and
  `ConfiguredWorkflow` hardcoded "completed"/"success" there, hiding it from
  `last_run_status` and the workflow list and detail views. `WorkflowSpec` gains a
  `summarize_output` hook so each workflow's real outcome surfaces as
  `completed_with_errors` / `success_with_errors`, gated by a `workflow.patched()`
  marker so existing histories keep replaying deterministically.
- **`seizu whoami` crashed with a `KeyError`** (#235): it read `/api/v1/me`'s
  fields at the top level instead of under the response's `user` key, which moved
  when RBAC permissions were introduced. It now also prints the resolved role and
  permissions, for auth debugging.

## [4.0.0] - 2026-07-23

The headline of this release is **staged, configurable Temporal workflows**:
scheduled queries grow into `Workflow`s with sequential stages, parallel
activities per stage, and named outputs referenced by later stages — served
from a new top-level `/app/workflows` page and `/api/v1/workflows` API, with
the old scheduled-query UI/API kept as a compatibility alias. Cartography
intel syncs move onto the same engine via a dedicated Temporal worker image.

This release has real breaking edges — an env var rename with no
back-compat shim, and a rejected-on-save (though transparently
migrated-on-read) legacy activity shape — see
[Breaking changes](#breaking-changes-400) and
[Upgrade notes](#upgrade-notes-400) before deploying.

### ⚠️ Breaking changes {#breaking-changes-400}

- **Cartography credential env vars are now namespaced** (#228). `NIST_NVD_TOKEN`,
  `CROWDSTRIKE_CLIENT_ID`, `CROWDSTRIKE_CLIENT_SECRET`, `PAGERDUTY_API_KEY`, and
  `OKTA_API_KEY` are renamed to `CARTOGRAPHY_NIST_NVD_TOKEN`,
  `CARTOGRAPHY_CROWDSTRIKE_CLIENT_ID`, `CARTOGRAPHY_CROWDSTRIKE_CLIENT_SECRET`,
  `CARTOGRAPHY_PAGERDUTY_API_KEY`, and `CARTOGRAPHY_OKTA_API_KEY`, alongside many
  new `CARTOGRAPHY_<MODULE>_*` variables covering the rest of Cartography
  0.139.0's intel modules. **There is no fallback to the old names** — rename
  them in your `.env` or the corresponding module silently syncs without
  credentials after upgrading.
- **Code-defined workflows are top-level activity types, not a generic
  `workflow` sub-type** (#227, addresses #223). `cve_repo_report`,
  `cve_dependency_remediation`, and `cartography_sync` are now their own
  activity types in the workflow editor; a new `WorkflowSpec` in
  `WORKFLOW_REGISTRY` automatically becomes one.
  - **Breaking on save, migrated on read:** stored definitions using
    `type: workflow` + `parameters.workflow` (and the legacy `temporal`
    scheduled-query action) keep running — they're migrated transparently
    when loaded, including by the Temporal worker — but new saves must use
    the top-level types. Editing a legacy definition in the UI saves it in
    the canonical shape. Anything that creates/updates workflow or
    scheduled-query definitions directly against the REST/MCP API (rather
    than through the UI) with the old shape will start getting rejected.
  - The cartography activity config is now an ordered **Intel modules** list
    (`module_runs`: `{module, params}` entries executed sequentially, with an
    "Add intel module" button and per-module parameter sub-forms). The
    `modules` and advanced `pipeline` JSON fields are removed (stored configs
    are migrated on read). `create-indexes` and `analysis` are no longer
    injected implicitly — they're ordinary selectable modules; migrated
    configs get them materialized explicitly, preserving behavior.
  - Operators with a custom `WORKFLOW_ACTIVITY_MODULES` value should drop
    `reporting.scheduled_query_modules.workflow` (or `.temporal`) from it;
    stale entries are skipped with a warning instead of failing worker
    startup. The deprecated legacy scheduled-query worker
    (`ENABLE_SCHEDULED_QUERIES=true`) can no longer execute stored `temporal`
    actions.
  - `GET /api/v1/config` no longer serves `workflow_activity_dependent_schemas`
    (per-workflow fields are inlined into each type's
    `workflow_activity_definitions` entry), and
    `scheduled_query_action_dependent_schemas` is now always empty.
- **Legacy `/api/v1/scheduled-queries/*` endpoints and CLI/MCP scheduled-query
  tools only project "legacy-representable" items** (#221). A definition
  saved with multiple stages, cross-stage output references, or the new
  `trigger_workflows` chaining is no longer visible through the old
  endpoints — they 404 it — even though it's fully manageable through the
  new `/api/v1/workflows/*` API and `/app/workflows` UI. Existing
  single-stage definitions are unaffected until edited into the new shape.

### Added

**Staged configurable workflows** (#221)
- Scheduled queries are now `Workflow`s: an ordered list of **stages**, each
  running its activities **in parallel**; an activity can reference a named
  output from any earlier stage as input (query is an ordinary activity;
  its result is exposed to later stages as `$input`). New top-level
  `/app/workflows` page and `WorkflowItem`/`WorkflowVersion` REST API
  (`/api/v1/workflows`, plus `/versions` history), alongside the existing
  `/app/scheduled-queries` page and `/api/v1/scheduled-queries` API, which
  remain as compatibility aliases.
- New permissions `workflows:read`/`write`/`delete`, mapped 1:1 onto the
  existing `scheduled_queries:read`/`write`/`delete` built-in role grants.
  Custom roles that grant one alias transparently gain the other **for one
  compatibility release** — plan to add the `workflows:*` permissions
  explicitly to custom roles before they're removed.

**Cartography syncs via Temporal** (#219, #228)
- New `cartography_sync` workflow type runs Cartography intel-module syncs
  as ordinary workflow stages (sequential stages, parallel module runs per
  stage) instead of by hand, dispatched to a dedicated
  `seizu-cartography-worker` service/image holding only cartography
  credentials. Concurrent runs of the same module serialize on a Temporal
  child-workflow-ID mutex (`seizu-cartography-module:{module}`; waits are
  visible in the run history UI).
- `#228` widens the registry to cover every Cartography 0.139.0 intel module
  (see Breaking changes above for the credential env var rename that comes
  with it) and pins the sync-worker image to `0.139.0` by tag + digest.
  `make build_cartography_worker` / `make cartography_contract_test` verify
  the registry's flags against the pinned CLI.

**Post-completion workflow triggers & serialized runs** (#230, #231)
- A workflow's `trigger_workflows` list starts other workflows after it
  completes, letting operators chain pipelines (e.g. a sync feeding a
  report-refresh workflow) without a shared external scheduler.
- Overlapping runs of the *same* workflow definition (scheduled, watch-poll,
  manual, and chained triggers all included) now serialize: a second run
  waits for the first via a durable Temporal mutex instead of racing it; a
  third overlapping run is skipped outright rather than queuing unbounded.
  The workflow list and detail pages show live run status, including
  "waiting" runs.

**Other**
- Docs for the chat assistant's full settings reference, permissions, and
  the orchestrator; Pages deploys switched to `actions/deploy-pages` so a
  green docs build can no longer silently ship a stale site (#218).

### Fixed

- CI checks (CodeQL, and the dependency-remediation PR-CI-watch loop) now
  run correctly against pull requests opened from forks, unblocking
  fork-mode (`REMEDIATION_USE_FORK`) remediation PRs that were previously
  stuck with no analysis ever posted (#225, #226).

### Security

- Bumped `mcp` 1.27.1 → 1.28.1 (#224).

### Configuration

| Variable | Default | Purpose |
|---|---|---|
| `CARTOGRAPHY_<MODULE>_*` | — | Namespaced per-module credentials; **renamed**, see Breaking changes |
| `CARTOGRAPHY_TASK_QUEUE` | — | Task queue the dedicated cartography sync worker listens on |
| `CARTOGRAPHY_MODULE_WAIT_SECONDS` | — | Bound on waiting for a same-module mutex before failing the run |

### Upgrade notes {#upgrade-notes-400}

1. **Rename cartography credential env vars** before upgrading any
   deployment that runs the cartography profile or the Temporal
   `cartography_sync` workflow: `NIST_NVD_TOKEN` →
   `CARTOGRAPHY_NIST_NVD_TOKEN`, `CROWDSTRIKE_CLIENT_ID`/`_SECRET` →
   `CARTOGRAPHY_CROWDSTRIKE_CLIENT_ID`/`_SECRET`, `PAGERDUTY_API_KEY` →
   `CARTOGRAPHY_PAGERDUTY_API_KEY`, `OKTA_API_KEY` →
   `CARTOGRAPHY_OKTA_API_KEY`. Check `.env.example` for the full expanded set
   if you sync other modules.
2. **If anything other than the Seizu UI writes workflow or scheduled-query
   definitions** (a script against the REST/MCP API, an IaC template, a
   seeded YAML using a `type: workflow` activity), update it to the
   top-level activity types before this release — existing *stored* data
   migrates transparently on read, but new saves in the old shape are
   rejected.
3. **Audit custom (non-built-in) roles** that grant `scheduled_queries:*`
   and add the matching `workflows:*` permission explicitly — the automatic
   alias is a one-release compatibility bridge, not a permanent equivalence.
4. **If you have automation against `/api/v1/scheduled-queries/*`**, be
   aware that any definition edited into a multi-stage/cross-stage shape
   will disappear from those endpoints (404) — migrate that automation to
   `/api/v1/workflows/*`.

## [3.1.0] - 2026-07-13

The headline of this release is a **LangGraph-backed AI chat assistant** with
MCP tool integration, plus everything built on top of it over the following
seven weeks: recurring **scheduled chats**, **Temporal workflow**
orchestration, a **sandboxed code-execution** tool, and an end-to-end
**automated CVE dependency remediation** pipeline that opens PRs from an
AI coding agent. Also: run-now for scheduled queries/chats, minute-granularity
structured schedules, and live panel previews in the report editor.

This is an additive, opt-in release — no required configuration changes and
no removed functionality. Chat and everything built on it are off by default
(`CHAT_ENABLED=false`); see [Upgrade notes](#upgrade-notes-310) for what to
set to turn it on, and the one API behavior change worth knowing about before
you deploy.

### Added

**Chat assistant** (#173)
- `POST /api/v1/chat/stream` (SSE, Vercel AI SDK UI Message Stream) and
  `GET /api/v1/chat/history` back a new chat UI at `/app/chat`. Multi-provider
  LLM support via LiteLLM (`CHAT_LLM_PROVIDER`/`CHAT_LLM_MODEL`), progressive
  MCP tool/skill disclosure, Markdoc-rendered responses, and a user-approval
  ("confirmation") flow for mutating tool calls, grouped per LLM turn.
- New permissions: `chat:use` (Viewer+), `chat:tools:call` / `chat:skills:call`
  (Editor+) — gate the endpoint and tool/skill execution on top of each tool's
  own underlying permission.
- Gated end-to-end by `CHAT_ENABLED` (default **off**); once enabled,
  `CHAT_LLM_PROVIDER` defaults to keyless `mock` echo mode until a real
  provider is configured.

**Scheduled chats & headless agent runs** (#191, #192)
- Recurring headless agent runs (prompt + trigger, no Cypher) managed from a
  new `/app/scheduled-chats` page, with full version history and a run-session
  viewer. Hourly/daily/monthly schedules and watch-scan triggers.
- Headless runs execute as the schedule's *creator*, under their own RBAC.
  Confirmation bypass is gated by the new `chat:bypass_permissions`
  permission (Editor+) and AUDIT-logged per call.
- New permissions: `chat:schedule` (Editor+, owner-scoped CRUD),
  `chat:schedule:read_all` (Admin, cross-user visibility).
- Dedicated detail pages for both scheduled chats and scheduled queries
  (`/app/scheduled-chats/:id`, `/app/scheduled-queries/:id`), replacing the
  old list-page modal.

**Temporal workflows** (#191, #212)
- New `temporal` scheduled-query action starts a named, deterministic
  Temporal workflow with the query results; `python -m reporting.temporal_worker`
  hosts workflow/activity code. Ships with `cve_repo_report` (per-repo CVE
  assessment chats) and `cve_dependency_remediation` (below).
  `TEMPORAL_ENABLED_WORKFLOWS` allowlists dispatchable workflows.
- Scheduled query detail pages now show past workflow runs with a per-activity
  breakdown (status, attempts, retries, failures, input/result previews);
  payload previews require `scheduled_queries:write`.

**Sandbox delegation** (#198)
- `sandbox__delegate`, a chat-only built-in that lets the agent delegate code
  execution and file operations (`run_python`, `run_bash`, `read_file`,
  `write_file`, `list_files`) to an ephemeral, network-isolated E2B sandbox,
  with the run's own tool calls surfaced live in the chat UI. Gated by
  `SANDBOX_ENABLED` (default **off**) and the new `sandbox:delegate`
  permission (Editor+).

**Automated CVE dependency remediation** (#201, #205, #210)
- The `cve_dependency_remediation` Temporal workflow runs a headless coding
  agent (Claude Code, Codex, or opencode) in ephemeral sandboxes to upgrade a
  vulnerable dependency — including any compatibility code changes — and open
  a PR, with two-sandbox credential isolation so the GitHub token never shares
  a VM with untrusted agent/repo code.
- Post-push, the workflow watches the PR's CI and, on upgrade-caused failures,
  runs bounded fix-mode agent sessions or posts a triage comment for unrelated
  failures.
- Optional fork mode (`REMEDIATION_USE_FORK`) for orgs that don't want the bot
  writing branches directly into target repositories.
- No per-user permission and no single enable flag — reachable only through an
  admin-managed scheduled query's `temporal` action, and only runs when
  `REMEDIATION_GITHUB_TOKEN` + an agent API key are configured.

**Scheduling improvements** (#206, #209)
- **Run now**: `POST /api/v1/scheduled-queries/{id}/run` and
  `POST /api/v1/chat/schedules/{id}/run` trigger an immediate run on the next
  worker poll, even when the job is disabled. Surfaced as a row action, a
  `seizu scheduled-queries run <id>` CLI command, and an MCP builtin.
- **Structured schedules** for scheduled queries, extended to minute
  granularity: the `schedule` field (`interval`/`hourly`/`daily`/`monthly`,
  all UTC) generalizes the scheduled-chats scheduling model. The legacy
  `frequency` field still works but is deprecated; editing a legacy query in
  the UI migrates it to an equivalent schedule on save.

**Report editing** (#195)
- Report edit mode now renders **live panels** reflecting unsaved edits
  (Cypher/params/settings) instead of static skeletons, using the same
  ad-hoc, read-only query path every report editor already has access to.

**Other**
- `GET /api/v1/graph/schema` now also returns index metadata (#173).
- New `GET /api/v1/sync-metadata/values` backs autocomplete for watch-scan
  fields (#191).
- Report authoring skillset seeded for the chat agent (staged
  clone-review-apply-cleanup workflow for report changes) (#200).
- Tagged development release publishing: dev-tagged builds now publish
  matching GHCR images for the full app, server, and CLI (#199).

### Changed

- `POST /api/v1/query/{adhoc,report,history}` now return **400** with
  `{"errors": [...], "warnings": [...]}` for Neo4j `ClientError`s (bad Cypher,
  constraint violations, etc.), instead of the previous **500** with
  `{"error", "code", "details"}`. Other Neo4j errors still return 500
  unchanged (#191).
- Dependabot now only opens PRs for security advisories, not routine version
  bumps (#189).

### Security

- Bumped `cryptography`, `pyjwt`, `python-multipart`, `starlette`, and
  `aiohttp` to patched versions, closing several HIGH-severity advisories
  (SSRF, DoS, algorithm-confusion/forgery) (#194).
- Bumped `langsmith`, `pydantic-settings`, `vite`, `ws`, `markdown-it`, and
  `@babel/core` to patched versions (#197).
- Bumped `joserfc` 1.6.5 → 1.6.8 (#202) and `starlette` 1.0.0 → 1.0.1 (#181).

### Configuration

This release adds a large family of new, all-optional settings for chat,
scheduled chats, Temporal, sandbox delegation, and CVE remediation — see
`.env.example` / `reporting/settings.py` for the full list. The ones worth
knowing before you deploy:

| Variable | Default | Purpose |
|---|---|---|
| `CHAT_ENABLED` | `false` | Registers chat routes/UI/checkpoint storage |
| `CHAT_LLM_PROVIDER` | `mock` | `mock` = keyless echo; any other value routes through LiteLLM |
| `CHAT_SCHEDULES_ENABLED` | `true` | Scheduled chats routes/UI/worker (no-op unless `CHAT_ENABLED=true`) |
| `SANDBOX_ENABLED` | `false` | `sandbox__delegate` chat tool |
| `TEMPORAL_WORKER_ENABLED` | `true` | Gates the separate `seizu-temporal-worker` process only |
| `REMEDIATION_GITHUB_TOKEN` | — | Enables CVE dependency remediation once set (+ an agent API key) |

New docker-compose services (dev only, not profile-gated): `temporal`,
`minio` (+ `minio-create-bucket`), `postgres-create-chat-checkpoint-db`,
`seizu-scheduled-chats`, `seizu-temporal-worker`. `make up` now pulls and
starts these by default.

### Upgrade notes {#upgrade-notes-310}

1. **Chat is off by default.** `CHAT_ENABLED=false` means upgrading changes
   nothing for existing deployments — no new nav item, no new routes, no
   checkpoint storage initialized. To turn it on, set `CHAT_ENABLED=true`;
   `CHAT_LLM_PROVIDER` defaults to keyless, deterministic `mock` echo mode
   until you also configure a real provider, so enabling it is still safe to
   do before wiring up an LLM.
2. **Built-in roles already carry the new chat permissions**, inert until you
   enable the feature: once `CHAT_ENABLED=true`, Viewer gets `chat:use`;
   Editor additionally gets `chat:tools:call`, `chat:skills:call`,
   `chat:bypass_permissions`, `chat:schedule`, and `sandbox:delegate`; Admin
   additionally gets `chat:schedule:read_all`. If you use custom (non-built-in)
   roles, review whether they should include these before enabling chat.
3. **If you parse query-endpoint error responses**, note the shape/status
   change for Neo4j `ClientError`s described above.
4. **SQL backend**: new tables/columns are created/added automatically on
   startup (inline `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` migrations,
   consistent with the existing pattern) — no manual migration step.
5. To enable **CVE dependency remediation**, set `REMEDIATION_GITHUB_TOKEN`
   and an agent API key, then add a `temporal` action (workflow
   `cve_dependency_remediation`) to a watch-scan scheduled query. Everyone
   else is unaffected.

## [3.0.0] - 2026-05-23

The headline of this release is a security-hardening rewrite of the browser
authentication flow: OIDC moves from an in-browser library to a
**backend-for-frontend (BFF)** design where the IDP refresh token never reaches
JavaScript. This is a **breaking change for any deployment with auth enabled** —
see [Upgrade notes](#upgrade-notes-300) before deploying.

### ⚠️ Breaking changes

- **Browser auth is now a backend-for-frontend flow** (#147). The OIDC
  Authorization Code + PKCE exchange happens on the server, not in the browser.
  The IDP refresh token lives only in an AES-256-GCM-encrypted, HttpOnly,
  SameSite=Strict cookie; the access token stays in React state and is never
  persisted. The `oidc-client-ts` browser library has been removed entirely.
- **IDP redirect URI changed.** The SPA-served `/auth/callback` route is gone;
  the backend now handles the redirect at **`/api/v1/auth/callback`**. Update
  the allowed redirect URIs in your identity provider.
- **`SESSION_TOKEN_ENCRYPTION_KEY` is now required when auth is enabled.**
  Without it the backend cannot encrypt the session cookie and will fail to
  start the auth flow.
- **`OIDC_REDIRECT_URI` is no longer hardcoded** in `docker-compose.yml`. The
  backend derives the callback from each request's host, fixing the
  `:3000`-vs-`:8080` dev split.

### Added

- **Encrypted session cookie** carrying `{refresh_token, issued_at,
  absolute_expiry}`. Rolling refreshes can never extend the cookie past the
  IDP's absolute expiry — enforced both by browser `Max-Age` and on decrypt as
  defense-in-depth (#147).
- **Four BFF auth routes:** `GET /api/v1/auth/login`,
  `GET /api/v1/auth/callback`, `POST /api/v1/auth/refresh`,
  `POST /api/v1/auth/logout` (#147).
- **CSRF protection** via a pure-ASGI middleware that requires `X-Seizu-Csrf` on
  mutating requests whenever the session cookie is present. Bearer-only clients
  (CLI, MCP, programmatic) are exempt and cannot downgrade the check (#147).
- **ID-token validation** on the code exchange — signature (via discovery
  JWKS), audience, issuer, and login nonce — gated by `OIDC_VALIDATE_ID_TOKEN`
  (#147).
- **RFC 7662 token introspection fallback** (`OIDC_ENABLE_TOKEN_INTROSPECTION`)
  for opaque (non-JWT) access tokens, shared by the REST resource server and the
  MCP auth middleware (#147).
- **Refresh-token revocation on logout** (`OIDC_REVOKE_REFRESH_TOKEN_ON_LOGOUT`),
  best-effort against the IDP's revocation endpoint (#147).
- **Cross-provider compatibility:** `OIDC_AUTHORIZE_EXTRA_PARAMS` (e.g. Google's
  `access_type=offline,prompt=consent`) so non-`offline_access` providers still
  issue refresh tokens (#147).
- **Shared list-view component library** adopted across all 13 consumers (6 list
  pages, 7 version-history pages, 2 detail dialogs): `RowMenu`,
  `ListPageHeader`, `ListViewState`, `ConfirmDeleteDialog`, and `DetailDialog`
  (+ `DetailSection`/`DetailCodeBlock`), all with tests. Net −1.8k lines of
  copy-pasted markup (#149).

### Changed

- Replaced the hand-rolled OIDC client with **authlib** (`AsyncOAuth2Client`,
  `token_endpoint_auth_method="none"` + PKCE) for RFC 6749/7636/OIDC mechanics
  and IDP-specific quirks (#147).
- `/auth/refresh` is serialized across browser tabs via the Web Locks API, with
  a module-level in-flight dedupe (also fixes a React StrictMode double-refresh
  race against rotating refresh tokens) (#147).
- AES-GCM associated data domain-separates the session and OAuth-state cookies
  that share the encryption key; cookies are scoped to `/api/v1/auth` (#147).
- Split-hostname support: authorize URLs are rewritten to the external origin
  when discovery uses an internal host (Docker dev), with
  `AUTHENTIK_HOST_BROWSER` as the cleaner path for Authentik (#147).
- `AGENTS.MD` compressed ~500→~259 lines, replacing duplicated tables (env vars,
  endpoints, brand colors, fuzzing) with pointers to their canonical sources
  (#149).

### Fixed

- Preserve the `Host` header through the Vite dev proxy (`changeOrigin: false`)
  so the backend derives the correct callback URL in dev (#147).
- OAuth callback errors are no longer reflected; required identity claims are
  guarded and optional profile claims used for display (#147).
- Removed the `NOTICE` reference to Lyft, which never held copyright (#144).

### Configuration

New environment variables (documented in `.env.example` /
`reporting/settings.py`):

| Variable | Default | Purpose |
|---|---|---|
| `SESSION_TOKEN_ENCRYPTION_KEY` | — (**required w/ auth**) | AES-256-GCM key for the session cookie |
| `SESSION_COOKIE_NAME` | `seizu_session` | Session cookie name |
| `SESSION_COOKIE_MAX_AGE_SECONDS` | `64800` | Session cookie lifetime |
| `OIDC_CLIENT_SECRET` | — | For confidential-client IDPs |
| `OIDC_TOKEN_ENDPOINT_AUTH_METHOD` | `none` | Token endpoint auth method |
| `OIDC_REVOCATION_ENDPOINT_AUTH_METHOD` | `none` | Revocation endpoint auth method |
| `OIDC_REVOKE_REFRESH_TOKEN_ON_LOGOUT` | `true` | Revoke refresh token on logout |
| `OIDC_REFRESH_TOKEN_FALLBACK_TTL_SECONDS` | `2592000` | Fallback when IDP omits `refresh_expires_in` |
| `OIDC_AUTHORIZE_EXTRA_PARAMS` | — | Extra authorize params (e.g. Google offline) |
| `OIDC_ENABLE_TOKEN_INTROSPECTION` | `false` | RFC 7662 fallback for opaque tokens |
| `OIDC_INTROSPECTION_ENDPOINT_AUTH_METHOD` | inherits | Introspection endpoint auth method |
| `OIDC_DISCOVERY_CACHE_TTL_SECONDS` | `3600` | Bounds discovery/JWKS staleness |
| `OIDC_VALIDATE_ID_TOKEN` | `true` | Validate ID token on code exchange |

### Upgrade notes {#upgrade-notes-300}

1. **Generate and set `SESSION_TOKEN_ENCRYPTION_KEY`** (required when auth is
   enabled):
   ```bash
   python -c 'import base64,os; print(base64.b64encode(os.urandom(32)).decode())'
   ```
2. **Update your IDP's allowed redirect URIs** to
   `https://<your-host>/api/v1/auth/callback` (the SPA `/auth/callback` is
   removed).
3. **Remove any hardcoded `OIDC_REDIRECT_URI`** — the backend now derives it from
   the request host.
4. For **non-`offline_access` providers** (e.g. Google), set
   `OIDC_AUTHORIZE_EXTRA_PARAMS=access_type=offline,prompt=consent`.
5. For IDPs issuing **opaque access tokens**, set
   `OIDC_ENABLE_TOKEN_INTROSPECTION=true`.
6. Existing users holding the old `path=/` session cookie will briefly see two
   cookies in devtools until they log out and back in; the stale cookie is
   harmless.

## [2.3.0] - 2026-05-20

Dependency and tooling maintenance release.

### Changed

- Bumped frontend dependencies, patched audit vulnerabilities, and fixed the
  Docker build (#141).
- Bumped Python dependencies (python-minor-and-patch group) and docs
  `myst-parser` (#142).
- Bumped CI actions, migrated ESLint to v10, and bumped TypeScript to 6 (#140).
- Bumped `goauthentik/server` 2026.2.2 → 2026.2.3 (#136) and `idna` 3.14 → 3.15
  (#143).

## [2.2.0] - 2026-05-19

### Changed

- Hardened the Cypher validation fuzzing suite — expanded attack-vector
  coverage (write/DDL, disallowed procedures, `USE`, admin/catalog,
  `LOAD CSV` SSRF, APOC/GDS/GenAI functions, unicode/homoglyph) (#126).

## [2.1.0] - 2026-05-14

### Added

- Fuzz coverage for the query validator (#93).
- OpenSSF Scorecard workflow (#92).
- Dependabot configuration (#94).

### Changed

- Replaced and expanded documentation screenshots; updated docs for current
  Seizu workflows (#122, #124).
- Pinned external CI and Docker dependencies; bumped Python base image
  3.12 → 3.14 and numerous CI/docs/frontend dependencies (#115, #96, #118, and
  related Dependabot PRs).

### Fixed

- Surface report-mutation backend errors in the UI (#120).
- Constrained `urllib3` to a patched version (#119).

## [2.0.0] - 2026-05-12

The foundational Seizu platform release — a ground-up rebuild of the runtime,
frontend, storage, auth, and integrations.

### Platform & runtime

- Migrated the backend from Flask/gevent through APIFlask to **FastAPI +
  asyncio** with fully async I/O (#28, #31).
- Migrated to **Pydantic v2, Python 3.12**, and `myst-parser` (#4).
- Switched Python tooling to **uv** and packaged Seizu (#90).
- Added configurable timeouts for all outbound calls and FastAPI requests (#75).

### Frontend

- Migrated the frontend from **JavaScript to TypeScript** (#6), from **yarn to
  bun** (#5), and from **webpack/CRA to Vite** (#15).
- Replaced Nivo with **MUI X Charts** and added a graph panel (#21).
- Editable reports UI with create/edit/delete and **version history** (#19, #20).
- Report panel editor improvements: per-panel heights via `react-grid-layout`,
  multi-threshold colors, row reordering, move-panel-between-rows, collapsible
  rows, optional headers, and type-representative skeletons (#66, #67, #70, #71).
- WYSIWYG markdown editor for panels and skill templates; markdown rendering via
  **Markdoc** (#45, #57, #62, #85).
- Query console with history, dedicated history/schema endpoints, and graph
  panel UX improvements (#22, #37, #58, #84).
- Clone reports (#59), report-level private/public access (#60), and pinned
  reports with sidebar filtering (#40).

### Storage & configuration

- Store report/dashboard configs in the database with a **pluggable backend**
  (DynamoDB + SQLModel) (#14).
- Track scheduled query results and moved distributed locking to the report
  store (#42).
- Scheduled query management with version history, schema-driven action forms,
  and a statsd action plugin (#26, #61).

### Auth, RBAC & identity

- Generic **OIDC JWT auth** with an Authentik dev identity provider (#10).
- **RBAC**: permissions, built-in roles, user-defined roles, and JWT-claim
  resolution, with permission-gated UI (#38, #39).
- Persistent user store with JIT provisioning and user identity display (#24).
- Role management UI and logout menu (#56).

### MCP, CLI & integrations

- **MCP server** with user-defined toolsets and tools, plus built-in tool groups
  for managing Seizu (#33, #51).
- User-defined MCP **skills** (#53).
- **seizu CLI** with auth, OS keyring support, pip packaging, toolset/tool
  management, and seed/export (#29, #34).

### Security

- Added the `/api/v1/query` endpoint with Cypher validation; pass params through
  validation and execution and drop cypher-guard (#8, #13).
- Hardened Cypher validation and Neo4j dev security (#54).
- Migrated frontend queries to the backend API, removing direct Neo4j auth (#9).
- CSP nonce support for MUI styles and tightened CSP (#43, #44).

### Branding & docs

- Space-themed brand refresh: logos, design tokens, and chart palette (#48).
- Space-themed docs splash page; switched Sphinx to the Shibuya theme and
  isolated docs deps (#46, #47).

## [1.0.0] - 2022-06-08

Initial release of the original reporting tool that Seizu was built from —
Dockerized build, GitHub Container Registry publishing, and quickstart docs.

[7.0.0]: https://github.com/mappedsky/seizu/compare/v6.1.0...v7.0.0
[6.1.0]: https://github.com/mappedsky/seizu/compare/v6.0.0...v6.1.0
[6.0.0]: https://github.com/mappedsky/seizu/compare/v5.7.1...v6.0.0
[5.7.1]: https://github.com/mappedsky/seizu/compare/v5.7.0...v5.7.1
[5.7.0]: https://github.com/mappedsky/seizu/compare/v5.6.0...v5.7.0
[5.6.0]: https://github.com/mappedsky/seizu/compare/v5.5.0...v5.6.0
[5.5.0]: https://github.com/mappedsky/seizu/compare/v5.4.0...v5.5.0
[5.4.0]: https://github.com/mappedsky/seizu/compare/v5.3.0...v5.4.0
[5.3.0]: https://github.com/mappedsky/seizu/compare/v5.2.0...v5.3.0
[5.2.0]: https://github.com/mappedsky/seizu/compare/v5.1.0...v5.2.0
[5.1.0]: https://github.com/mappedsky/seizu/compare/v5.0.0...v5.1.0
[5.0.0]: https://github.com/mappedsky/seizu/compare/v4.2.0...v5.0.0
[4.2.0]: https://github.com/mappedsky/seizu/compare/v4.1.0...v4.2.0
[4.1.0]: https://github.com/mappedsky/seizu/compare/v4.0.0...v4.1.0
[4.0.0]: https://github.com/mappedsky/seizu/compare/v3.1.0...v4.0.0
[3.1.0]: https://github.com/mappedsky/seizu/compare/v3.0.1...v3.1.0
[3.0.0]: https://github.com/mappedsky/seizu/compare/v2.3.0...v3.0.0
[2.3.0]: https://github.com/mappedsky/seizu/compare/v2.2.0...v2.3.0
[2.2.0]: https://github.com/mappedsky/seizu/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/mappedsky/seizu/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/mappedsky/seizu/compare/v1.0.0...v2.0.0
[1.0.0]: https://github.com/mappedsky/seizu/releases/tag/v1.0.0
