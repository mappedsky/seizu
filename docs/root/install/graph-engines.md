# Graph engines: Neo4j and ArcadeDB

Seizu reads its graph over Bolt from either of two databases:

- **Neo4j** 5.26 or later (Community or Enterprise), the default.
- **ArcadeDB** 26.12 or later, with its Bolt plugin. Cartography writes to it unchanged.

Set `GRAPH_DB_ENGINE` to the one behind `NEO4J_URI`, on the web app and the Temporal worker:

| Setting | Values | Default |
|---------|--------|---------|
| `GRAPH_DB_ENGINE` | `neo4j`, `arcadedb` | `neo4j` |

Every other graph setting (`NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`, the timeouts, graph sync's
`GRAPH_SYNC_NEO4J_*`) means the same on both engines.

## The startup check

At startup, and before the first query on each connection, Seizu asks the server what it is and
compares the answer with `GRAPH_DB_ENGINE`. If they disagree, Seizu refuses to query it, and logs and
returns an error naming the value to set:

```text
GRAPH_DB_ENGINE is 'neo4j', but the server at bolt://graph:7687 identifies as 'Neo4j/5.26.0 compatible (ArcadeDB 26.12.1)': set GRAPH_DB_ENGINE=arcadedb
```

An unreachable server does not stop startup: the check runs again before the first query.

## What differs between the engines

Queries, reports, the query console, chat, graph sync and the MCP graph tools work the same on
both. These are the differences users and operators can see:

| | Neo4j | ArcadeDB |
|---|---|---|
| Property types per label | `CALL db.schema.nodeTypeProperties()` / `relTypeProperties()` | `CALL meta.nodetypeproperties()` / `meta.reltypeproperties()` (same columns) |
| `CALL db.schema.visualization()` | yields `nodes`, `relationships` | yields `name`, `type`, `properties` |
| Element ids | `4:<database uuid>:12` | `#12:0` |
| Plan row estimates | for every operator | only for queries ArcadeDB's optimizer plans; Seizu counts what other plans scan |
| Parameter type errors | reported by validation | reported when the query runs |

The query validator allows each engine's own schema procedures by default and refuses the other's.
Query generation and the chat agent are told which engine they write for.

ArcadeDB includes procedures modelled on APOC, which it can't turn off. Each is registered twice,
once with the `apoc.` prefix and once without: `do.when` and `apoc.do.when`, `merge.node` and
`apoc.merge.node`, `algo.pagerank` and `apoc.algo.pagerank`. The validator refuses them like any
procedure not on its allowlist.

An entry in `QUERY_VALIDATOR_ALLOWED_PROCEDURES` that ends in a dot allows every procedure under
that prefix, so on ArcadeDB `apoc.` allows all of these:

- `apoc.do.when`, which runs a query passed to it as a string, one the validator never checks;
- `apoc.merge.*` and `apoc.refactor.*`, which write (a read-only database user still stops the
  writes);
- `apoc.algo.*`, the graph algorithms, which can be costly in CPU and memory on a large graph.

ArcadeDB has no setting or permission that limits which procedures a user may call, so the
allowlist is the only control over that. Name the procedures you need one by one, such as
`apoc.meta.stats`, rather than allowing a prefix. The same holds on Neo4j, where `apoc.` also
allows APOC's file and network procedures.

## Running ArcadeDB securely

Give each service its own ArcadeDB user, and keep the root user for administration:

- **Seizu's queries** (`NEO4J_USER`): a group whose only access is `readRecord` on every type. Seizu
  also opens its sessions read-only, which ArcadeDB enforces.
- **Graph sync** (`GRAPH_SYNC_NEO4J_USER`): see
  [graph sync's ArcadeDB groups](graph-sync.md#arcadedb).
- **Cartography**: create, read, update and delete on every type, and `updateSchema`.

Declare users in `server-users.jsonl` with hashed passwords, not with Cypher `CREATE USER`, which
gives a new user admin rights on every database.

Run ArcadeDB's server in `test` or `development` mode, not `production`. In production mode
ArcadeDB replaces every error message sent to clients with "The request failed. Check the server log
for the details", so the query console, query generation and the chat agent cannot say what is wrong
with a query. Seizu logs a warning at startup when it sees this.

Also:

- bind the HTTP server (`arcadedb.server.httpIncomingHost`) to loopback, or keep its port off every
  network Seizu's users can reach: it carries ArcadeDB Studio and its MCP plugin;
- disable the MCP plugin in `mcp-config.json`;
- set `arcadedb.opencypher.loadCsv.allowFileUrls=false`,
  `arcadedb.opencypher.loadCsv.allowRemoteUrls=false` and `arcadedb.polyglotEngineEnabled=false`.

## In the dev stack

The dev stack's `neo4j` service can run either engine, on the same name and Bolt port:

```bash
make arcadedb        # ArcadeDB, locked down as above
make neo4j_current   # Neo4j 5.26
make neo4j_latest    # the newest Neo4j tested
make down && make up
```

Each target sets `COMPOSE_FILE` and `GRAPH_DB_ENGINE` in `.env`. `make arcadedb` also generates a
password for each service's user into `.env` (once), and writes their hashes to
`.compose/arcadedb/config/server-users.jsonl`. Neo4j runs without authentication in dev and ignores
them. Each engine keeps its own volume, so switching loses no data; run the `make sync_*` targets to
fill a new one.

`make test_graph_live` runs the validator's and the per-engine integration tests against whichever
engine is selected. CI runs them on Neo4j 5.26, the newest Neo4j tested, and ArcadeDB.
