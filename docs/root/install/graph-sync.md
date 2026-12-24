# Graph sync

## Purpose

Graph sync copies metadata about selected Seizu records into Neo4j, next to the data cartography
loads, so they can be joined to the rest of the graph from Cypher, report panels, tools and the chat
assistant. A synced report becomes a `SeizuReport` node with its id, name, version and space. A synced
space becomes a `SeizuSpace` node, and its sub-spaces become `SeizuSubspace` nodes, linked to the
reports filed in them. Workflows, toolsets and their tools, agent plugins and their skills, and the
pull requests CVE remediation opens can be synced too. A remediation is linked to the repository it
changes and to the CVE findings it addresses, so open vulnerabilities can be checked against the
fixes already in flight. [Workflow plugins](../dev/workflow-plugins.html) can offer datasets too, such
as the last [Trivy scan](trivy-image-scan.html) of each container image.

Report contents (markdown, captions and Cypher) are never copied to the graph. To find reports by
their contents, use [report search](dashboard.html#searching-reports), which applies each user's own
access to every report.

## What it exposes

**Neo4j has no per-record access control.** Everything graph sync writes can be read by anyone who can
run Cypher against the graph. That includes users who can author Cypher that others run: report
panels (`reports:write`), toolset tools (`tools:write`) and workflows (`workflows:write`), as well as
`query:execute`. With the built-in roles, that means editors and admins.

So graph sync only ever copies data that is fine for every one of those readers:

- **Only public reports, and only their current version.** Private reports (drafts) are not synced.
  If a report is made private or deleted, it is removed from the graph.
- **Only listed fields.** Each dataset copies a fixed set of fields. Identities (who created or edited
  a record), version comments and display settings are never copied, and neither is anything that
  runs: Cypher, skill instructions, scripts or workflow settings.

Each dataset is **off until an admin enables it**. The Graph Sync page lists what each dataset copies
and leaves out, and which roles can read the graph. Enabling a dataset requires confirming that every
one of those roles may read its data. Seizu records who confirmed it and when.

**An upgrade can add to what an enabled dataset copies,** without asking again. The
[upgrade notes](upgrading.html) say what each release adds. Read them before you upgrade, and
disable a dataset first if you don't want the addition in the graph.

| Dataset | Graph labels | Copies |
|---------|--------------|--------|
| Reports | `SeizuReport` | Public reports' id, name, current version number and when it was saved, linked to their space and sub-space |
| Spaces | `SeizuSpace`, `SeizuSubspace` | Space and sub-space names and descriptions, linked to synced reports |
| Workflows | `SeizuWorkflow` | Name, whether it is enabled, version, schedule type, whether it runs after syncs, and the kinds of activity it runs |
| Toolsets | `SeizuToolset`, `SeizuTool` | Toolset and tool names, descriptions, whether each is enabled and its version, with each tool linked to its toolset |
| Skills | `SeizuPlugin`, `SeizuSkill` | Agent plugin and skill names, titles, descriptions and whether each is enabled, with each skill linked to its plugin |
| Remediations | `SeizuRemediation` | Each remediation pull request's repository, number, URL, state, package and versions, and CVE ids, linked to the repository, the CVE findings, the workflow that opened it and any pull request that superseded it |
| Image scans | `SeizuTrivyImageScan` | How the last Trivy scan of each image ended (`completed`, `failed` or `refused`), why it was not completed as a code, and when, with its digest and name, and the time and number of vulnerabilities by severity of the last completed scan, linked to the image |

## Querying synced nodes

Every synced node belongs to one Seizu installation, represented by a `SeizuInstance` node with a
`SEIZU_RESOURCE` relationship to each of them. Each node is keyed by the installation's
`deployment_id` together with the id Seizu uses for the record, under the record's own name. No node
has a plain `id` property, so a key is never confused with Neo4j's internal element id.

| Label | Key | Other properties | Relationships |
|-------|-----|------------------|---------------|
| `SeizuInstance` | `deployment_id` | `public_url` | `SEIZU_RESOURCE` to every node below |
| `SeizuReport` | `deployment_id`, `report_id` | `name`, `version`, `version_saved_at`, `space_id`, `subspace_id` | `SEIZU_IN_SPACE` to `SeizuSpace`, `SEIZU_IN_SUBSPACE` to `SeizuSubspace` |
| `SeizuSpace` | `deployment_id`, `space_id` | `name`, `description` | |
| `SeizuSubspace` | `deployment_id`, `subspace_id` | `name`, `space_id` | `SEIZU_PART_OF` to `SeizuSpace` |
| `SeizuWorkflow` | `deployment_id`, `workflow_id` | `name`, `enabled`, `version`, `schedule_type`, `runs_after_syncs`, `activity_types` | |
| `SeizuToolset` | `deployment_id`, `toolset_id` | `name`, `description`, `enabled`, `version` | |
| `SeizuTool` | `deployment_id`, `tool_id` | `name`, `description`, `enabled`, `version`, `toolset_id` | `SEIZU_PART_OF` to `SeizuToolset` |
| `SeizuPlugin` | `deployment_id`, `plugin_id` | `name`, `package_version`, `description`, `enabled`, `revision` | |
| `SeizuSkill` | `deployment_id`, `plugin_skill_id` (`<plugin_id>/<skill_id>`) | `plugin_id`, `skill_id`, `name`, `title`, `description`, `enabled` | `SEIZU_PART_OF` to `SeizuPlugin` |
| `SeizuRemediation` | `deployment_id`, `remediation_id` | `repository`, `repository_url`, `pr_number`, `pr_url`, `state`, `ecosystem`, `package`, `from_version`, `to_version`, `cve_ids`, `opened_at`, `workflow_id`, `superseded_by` | `SEIZU_OPENED_BY` to `SeizuWorkflow`, `SEIZU_SUPERSEDED_BY` to `SeizuRemediation`, `SEIZU_CHANGES` to `CodeRepository`, `SEIZU_ADDRESSES` to `CVE` |
| `SeizuTrivyImageScan` | `deployment_id`, `digest` | `image`, `requested_platform`, `status`, `reason`, `last_attempted_at`, `scanned_at`, `full_scanned_at`, `critical`, `high`, `medium`, `low`, `unknown` | `SEIZU_SCANNED` to `Image` |

A relationship to another Seizu node exists only while both datasets are enabled: a remediation is
linked to its workflow only if the Workflows dataset is synced too.
Every node except the instance also carries `seizu_dataset`, `seizu_content_hash` and
`seizu_synced_at`, which graph sync uses to reconcile. For example, the public reports in each space
of the production installation:

```cypher
MATCH (:SeizuInstance {deployment_id: 'prod'})-[:SEIZU_RESOURCE]->(r:SeizuReport)
MATCH (r)-[:SEIZU_IN_SPACE]->(s:SeizuSpace)
RETURN s.name AS space, collect(r.name) AS reports
```

### Remediations and cartography's ontology

A remediation links to cartography's data through its
[ontology](https://cartography-cncf.github.io/cartography/), so it works whichever source reported
the vulnerability:

- `SEIZU_CHANGES` goes to the `CodeRepository` whose `_ont_url` is the pull request's repository.
- `SEIZU_ADDRESSES` goes to every `CVE` node whose `_ont_cve_id` is one of the remediation's CVE ids,
  from any source (Dependabot, Trivy, CrowdStrike and others), except:
  - one reported only in other `CodeRepository` nodes, which this pull request does not fix;
  - a node of cartography's deprecated `cartography:cve` feed, which cartography deletes only while
    nothing else is linked to it.

Graph sync only ever matches these nodes; it never creates, changes or deletes them. When cartography
replaces a node, the relationship to it goes with it, and the next full check links the new node.

A `CVE` node can be shared by several repositories: each finding belongs to one repository, and points
to the `CVE` with `HAS_VULNERABILITY`. A fix in one repository links to that shared node, so ask about
the repository too. For example, CVEs found in a repository that has no open remediation pull request
for them, from any source:

```cypher
MATCH (c:CVE)<-[:HAS_VULNERABILITY]-(finding)-[:FOUND_IN]->(repo:CodeRepository)
WHERE NOT EXISTS {
  (repo)<-[:SEIZU_CHANGES]-(:SeizuRemediation {state: 'open'})-[:SEIZU_ADDRESSES]->(c)
}
RETURN repo._ont_fullname AS repository, collect(DISTINCT c._ont_cve_id) AS unremediated
```

Whether a finding is still open is not part of cartography's ontology for every source. To leave out
closed ones, add the source's own condition, such as `finding.state = 'open'` for Dependabot.

### Image scans

An image scan links to every `Image` in cartography's ontology whose `_ont_digest` is its digest, so an
image found in several registries has one scan. `status` and `last_attempted_at` are of the last attempt
to scan it: `completed`, `failed`, or `refused` by the Trivy worker's settings. The other times and the
numbers of vulnerabilities are of the last completed scan, and an image that has none lacks them. `reason`
is why the last attempt failed or was refused, as a [code](trivy-image-scan.html#why-an-image-was-not-scanned).
The error message is in the workflow's result only.

`digest` is the image's of one platform, and `image` is the name the workflow asked for, such as a
container's, with `requested_platform` the platform asked for with it, if any. A failed or refused image is included only if its digest is known. One named by tag is
missing if its registry is not allowed or did not answer, so look for those in the workflow's result.

For example, images whose last scan did not complete:

```cypher
MATCH (scan:SeizuTrivyImageScan)
WHERE scan.status <> 'completed'
RETURN scan.image AS image, scan.digest AS digest, scan.status AS status, scan.reason AS reason, scan.last_attempted_at AS attempted,
  scan.scanned_at AS last_completed
```

And images with no scan in the last week:

```cypher
MATCH (image:Image)
WHERE image._ont_digest IS NOT NULL AND NOT EXISTS {
  MATCH (image)<-[:SEIZU_SCANNED]-(scan:SeizuTrivyImageScan)
  WHERE datetime(scan.scanned_at) > datetime() - duration('P7D')
}
RETURN image._ont_digest AS digest
```

### Several installations in one graph

`deployment_id` is `SEIZU_DEPLOYMENT_ID`, or `default` when that is unset. Graph sync reads, links and
deletes only its own installation's nodes, so installations that share a Neo4j graph, such as
production and a staging copy restored from its database, must each set a different
`SEIZU_DEPLOYMENT_ID` on the Temporal worker. Installations that leave it unset count as one and
delete each other's nodes. `SEIZU_PUBLIC_URL`, when set on the worker, is written to the instance
node's `public_url`.

Changing `SEIZU_DEPLOYMENT_ID` starts a new installation in the graph: the nodes written under the old
id stay. To remove them, disable every dataset and wait for the purge before changing it. The
`SeizuInstance` node is removed once a purge leaves nothing linked to it.

## Enabling it

Graph sync runs on a Temporal Schedule, so it needs the Temporal worker.

1. Set `GRAPH_SYNC_ENABLED=true` on the web service **and** the Temporal worker, then restart both.
   This shows the **Graph Sync** page to admins and starts the sync schedule. It does not sync
   anything yet.
2. Open **Graph Sync** (requires `graph_sync:read`; `graph_sync:write` to change anything; both are
   in `seizu-admin` only).
3. Choose **Enable** on a dataset, review who can read the graph, and confirm. The next sync pass
   copies the dataset's records into the graph.

### Graph database user and schema

Nothing in this section is needed to start syncing. By default:

- Graph sync writes as `NEO4J_USER`, which must then be allowed to write. The worker logs a warning
  when it starts syncing.
- Graph sync creates its own constraints and indexes in Neo4j (`GRAPH_SYNC_MANAGE_SCHEMA=true`),
  before its first write and again every `GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS`, so a graph that
  was wiped gets them back. There is no schema to create by hand.

The rest of this section is optional hardening for Neo4j Enterprise Edition. Neo4j Community
Edition has no role-based access control: every user can write, and the separation below is not
available.

#### A dedicated user for graph sync (recommended on Enterprise)

`NEO4J_USER` runs the Cypher that users, report panels, tools and the chat assistant send. If that
user can also write, the database no longer backs up Seizu's query validation. Giving graph sync its
own user lets `NEO4J_USER` stay read-only.

On the Temporal worker only, set `GRAPH_SYNC_NEO4J_USER` and `GRAPH_SYNC_NEO4J_PASSWORD`, and
`GRAPH_SYNC_NEO4J_URI` if it differs from `NEO4J_URI`. The user needs:

- read and write access to nodes labelled `SeizuInstance`, `SeizuReport`, `SeizuSpace`,
  `SeizuSubspace`, `SeizuWorkflow`, `SeizuToolset`, `SeizuTool`, `SeizuPlugin`, `SeizuSkill`,
  `SeizuRemediation` and `SeizuTrivyImageScan`, and to `SEIZU_*` relationships;
- for the Remediations dataset, read access to nodes labelled `CodeRepository` and `CVE` **and
  traversal of every node and relationship type**, which shows that they exist but not their
  properties;
- for the Image scans dataset, read access to nodes labelled `Image`;
- the right to create constraints and indexes, unless an administrator creates them (see below).

The traversal grants are not optional. A remediation is not linked to a `CVE` that only other
repositories report, which graph sync checks by following relationships (such as `FOUND_IN`) from the
`CVE`, through the findings that point to it, to a `CodeRepository`. What the user cannot traverse is
invisible to it, so without the grants a remediation is linked to other repositories' CVEs too.

As an administrator, create a role with those privileges. For a database named `neo4j`:

<!-- graph-sync-grants: start -->
```cypher
CREATE ROLE seizu_graph_sync IF NOT EXISTS;
GRANT ACCESS ON DATABASE neo4j TO seizu_graph_sync;
// The labels, relationship types and property names it writes, the first time it writes them.
GRANT NAME MANAGEMENT ON DATABASE neo4j TO seizu_graph_sync;
// Its own nodes and relationships.
GRANT MATCH {*} ON GRAPH neo4j NODES SeizuInstance, SeizuReport, SeizuSpace, SeizuSubspace, SeizuWorkflow, SeizuToolset, SeizuTool, SeizuPlugin, SeizuSkill, SeizuRemediation, SeizuTrivyImageScan TO seizu_graph_sync;
GRANT CREATE ON GRAPH neo4j NODES SeizuInstance, SeizuReport, SeizuSpace, SeizuSubspace, SeizuWorkflow, SeizuToolset, SeizuTool, SeizuPlugin, SeizuSkill, SeizuRemediation, SeizuTrivyImageScan TO seizu_graph_sync;
GRANT DELETE ON GRAPH neo4j NODES SeizuInstance, SeizuReport, SeizuSpace, SeizuSubspace, SeizuWorkflow, SeizuToolset, SeizuTool, SeizuPlugin, SeizuSkill, SeizuRemediation, SeizuTrivyImageScan TO seizu_graph_sync;
GRANT SET PROPERTY {*} ON GRAPH neo4j NODES SeizuInstance, SeizuReport, SeizuSpace, SeizuSubspace, SeizuWorkflow, SeizuToolset, SeizuTool, SeizuPlugin, SeizuSkill, SeizuRemediation, SeizuTrivyImageScan TO seizu_graph_sync;
GRANT MATCH {*} ON GRAPH neo4j RELATIONSHIPS SEIZU_RESOURCE, SEIZU_IN_SPACE, SEIZU_IN_SUBSPACE, SEIZU_PART_OF, SEIZU_OPENED_BY, SEIZU_SUPERSEDED_BY, SEIZU_CHANGES, SEIZU_ADDRESSES, SEIZU_SCANNED TO seizu_graph_sync;
GRANT CREATE ON GRAPH neo4j RELATIONSHIPS SEIZU_RESOURCE, SEIZU_IN_SPACE, SEIZU_IN_SUBSPACE, SEIZU_PART_OF, SEIZU_OPENED_BY, SEIZU_SUPERSEDED_BY, SEIZU_CHANGES, SEIZU_ADDRESSES, SEIZU_SCANNED TO seizu_graph_sync;
GRANT DELETE ON GRAPH neo4j RELATIONSHIPS SEIZU_RESOURCE, SEIZU_IN_SPACE, SEIZU_IN_SUBSPACE, SEIZU_PART_OF, SEIZU_OPENED_BY, SEIZU_SUPERSEDED_BY, SEIZU_CHANGES, SEIZU_ADDRESSES, SEIZU_SCANNED TO seizu_graph_sync;
// Remediations: cartography's repositories and CVEs, and whatever connects them.
GRANT TRAVERSE ON GRAPH neo4j NODES * TO seizu_graph_sync;
GRANT READ {_ont_url} ON GRAPH neo4j NODES CodeRepository TO seizu_graph_sync;
GRANT READ {_ont_cve_id, _module_name} ON GRAPH neo4j NODES CVE TO seizu_graph_sync;
GRANT TRAVERSE ON GRAPH neo4j RELATIONSHIPS * TO seizu_graph_sync;
// Image scans: cartography's images.
GRANT READ {_ont_digest} ON GRAPH neo4j NODES Image TO seizu_graph_sync;
// Only with GRAPH_SYNC_MANAGE_SCHEMA=true (the default).
GRANT INDEX MANAGEMENT ON DATABASE neo4j TO seizu_graph_sync;
GRANT CONSTRAINT MANAGEMENT ON DATABASE neo4j TO seizu_graph_sync;
```
<!-- graph-sync-grants: end -->

Other workflow plugins' datasets have labels and relationship types of their own, which the Graph Sync
page and the plugin's documentation name. Add them to the same statements, with `READ` on the ontology
properties they link by.

Then grant the role to the user (`GRANT ROLE seizu_graph_sync TO <user>`). Graph sync's own grants
must not be narrowed by a `DENY` elsewhere, such as one on `CVE` properties or relationship types for
a role the same user also holds.

`GRAPH_SYNC_NEO4J_USER` falls back to `NEO4J_USER` only when graph sync connects to `NEO4J_URI`
itself. If `GRAPH_SYNC_NEO4J_URI` names another server, set `GRAPH_SYNC_NEO4J_USER`, or
`GRAPH_SYNC_NEO4J_NO_AUTH=true` if that server needs no credentials. Otherwise graph sync does not
run, and the worker logs why at startup.

#### Creating the schema as an administrator (optional)

To keep schema privileges away from graph sync's user too, set `GRAPH_SYNC_MANAGE_SCHEMA=false`
and drop the last two grants above. Graph sync then creates no constraints or indexes, so an
administrator must create them after installing, after each upgrade, and after adding or upgrading a
workflow plugin. Run this where the same plugins are installed:

```bash
python -m reporting.commands.graph_sync_schema | cypher-shell -u <admin> -p <password>
```

The output also creates graph sync's relationship types, which Neo4j Enterprise needs to exist before
a role can write them. Every statement is idempotent, so running it again is safe. The statements
are for `GRAPH_DB_ENGINE`; `--engine neo4j` or `--engine arcadedb` prints the other engine's.

#### ArcadeDB

On [ArcadeDB](graph-engines.md), give graph sync its own user in a group of its own on the graph's
database. The group in the dev stack's `.config/dev/arcadedb/server-groups.json` is the reference:

- `updateSchema` on the database, unless `GRAPH_SYNC_MANAGE_SCHEMA=false`;
- create, read, update and delete on each `Seizu*` type and `SEIZU_` relationship type, as listed
  in the grants above;
- create, read and update, but not delete, on every other type (`"*"`).

ArcadeDB cannot hold graph sync as closely as the Neo4j role does. Linking a remediation to a `CVE`
node writes to that node's own records, and cartography's nodes with several labels each have a
type of their own, such as `CVE~Risk`, which no grant on single labels covers. So graph sync's user
can set properties on cartography's nodes, though not delete them. ArcadeDB creates relationship
types as they are first written, so there are none to create up front.

## How changes reach the graph

Every change to a synced kind of record is recorded alongside the change itself, in the same
database transaction. A workflow running, or a remediation's CI state changing, is not a change to
anything synced and records nothing. Every `GRAPH_SYNC_INTERVAL_SECONDS` (default 30), a sync pass applies the recorded
changes: it reads each record's current state and writes or removes the record in the graph. So an
edit usually reaches the graph within one interval.

Every `GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS` (default an hour), each dataset is also checked in
full against the store, and anything that differs is repaired. The check rewrites only the records
that changed, and repairs the relationships from that dataset's nodes: it adds any that is missing and
removes any that points at the wrong node. That includes relationships to cartography nodes, which cartography may have
replaced or changed since, such as a finding that now belongs to another repository. **Resync** on the Graph Sync page queues a full check for the next pass.

If Neo4j is unreachable, the pass stops and the changes wait for the next one. A change that keeps
failing for another reason is retried `GRAPH_SYNC_MAX_ATTEMPTS` times, then dropped and logged at
error level. The next full check repairs it. The last failure of a full check is shown on the
dataset.

## Disabling it

**Disable** on a dataset removes every node that dataset wrote on the next pass, ahead of any other
waiting changes. Until a pass confirms the removal, the dataset shows **Purge pending** and its nodes
are still readable in the graph. Disabling needs no confirmation.

Setting `GRAPH_SYNC_ENABLED=false` stops syncing and removes the schedule, but **leaves synced nodes in
the graph**. To remove them, disable each dataset first and wait for a pass, then turn the setting off.

**Before removing a workflow plugin, disable its datasets** and wait for the purge. Without the plugin,
Seizu no longer knows those datasets: they leave the Graph Sync page, and their nodes stay in the graph.

## Coexisting with cartography

Graph sync only writes nodes with a `Seizu` label and relationships with a `SEIZU_` type, and only ever
deletes its own nodes. Cartography's cleanup jobs never match them, and graph sync's deletes never
touch cartography's data. The relationships from remediations end on cartography nodes, but
cartography's cleanup deletes relationships by its own types only, so they last until cartography
deletes the node itself.

## Settings

| Setting | Default | Controls |
|---------|---------|----------|
| `GRAPH_SYNC_ENABLED` | `false` | Makes graph sync available and runs its schedule |
| `GRAPH_SYNC_INTERVAL_SECONDS` | `30` | Seconds between sync passes |
| `GRAPH_SYNC_BATCH_SIZE` | `200` | Most changes one pass applies |
| `GRAPH_SYNC_RECONCILE_INTERVAL_SECONDS` | `3600` | Seconds between full checks of each dataset |
| `GRAPH_SYNC_MAX_ATTEMPTS` | `5` | Failed passes before a change is dropped and left to the full check |
| `GRAPH_SYNC_NEO4J_URI` | `NEO4J_URI` | Neo4j that graph sync connects to (Temporal worker only) |
| `GRAPH_SYNC_NEO4J_USER` | `NEO4J_USER` | Neo4j user graph sync writes as (Temporal worker only) |
| `GRAPH_SYNC_NEO4J_PASSWORD` | `NEO4J_PASSWORD` | Its password (Temporal worker only) |
| `GRAPH_SYNC_NEO4J_NO_AUTH` | `false` | Connect without credentials (Temporal worker only) |
| `GRAPH_SYNC_MANAGE_SCHEMA` | `true` | Whether graph sync creates its own constraints and indexes |
