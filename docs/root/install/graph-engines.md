# Graph engines: Neo4j and ArcadeDB

Seizu reads its graph over Bolt from either of two databases:

- **Neo4j** 5.26 or later (Community or Enterprise), the default.
- **ArcadeDB** 26.12.1 or later, with its Bolt plugin. Cartography writes to it unchanged.

Set `GRAPH_DB_ENGINE` to the one behind `NEO4J_URI`, on the web app and the Temporal worker:

| Setting | Values | Default |
|---------|--------|---------|
| `GRAPH_DB_ENGINE` | `neo4j`, `arcadedb` | `neo4j` |

Every other graph setting (`NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`, the timeouts, graph sync's
`GRAPH_SYNC_NEO4J_*`) means the same on both engines.

## The startup check

At startup, or before its first query if the graph was unreachable then, Seizu asks the server what
it is and compares the answer with `GRAPH_DB_ENGINE`. If they disagree, Seizu refuses to query it, and
logs and returns an error naming the value to set:

```text
GRAPH_DB_ENGINE is 'neo4j', but the server at bolt://graph:7687 identifies as 'Neo4j/5.26.0 compatible (ArcadeDB 26.12.1)': set GRAPH_DB_ENGINE=arcadedb
```

It also refuses an ArcadeDB older than 26.12.1, the first release whose Bolt server enforces the
client's transaction timeout (`NEO4J_QUERY_TIMEOUT`).

An unreachable server does not stop startup: the check runs again before the first query. A server
that passed is not checked again while Seizu runs, so restart the web app and the Temporal worker
after pointing `NEO4J_URI`'s address at a different server.

## What differs between the engines

Queries, reports, the query console, chat, graph sync and the MCP graph tools work the same on
both. These are the differences users and operators can see:

| | Neo4j | ArcadeDB |
|---|---|---|
| Property types per label | `CALL db.schema.nodeTypeProperties()` / `relTypeProperties()` | `CALL meta.nodetypeproperties()` / `meta.reltypeproperties()` (same columns) |
| `CALL db.schema.visualization()` | yields `nodes`, `relationships` | yields `name`, `type`, `properties` |
| Element ids | `4:<database uuid>:12` | `#12:0` |
| Plan row estimates | for every operator | only for queries ArcadeDB's optimizer plans; Seizu counts what other plans scan |
| Index lookups in plans | always shown | not shown for queries the optimizer does not plan; Seizu reads them from the query |
| Parameter type errors | reported by validation | reported when the query runs |
| Why a query failed | the database's message | the database's message, except in production mode (recommended), where Seizu reports the kind of error and hints from the query |

`graph__query` refuses risky plans on both engines alike. Where ArcadeDB's plan leaves out an index
lookup, Seizu treats the step as a lookup when the query matches that node on every property of an
index of its label, in its property map or in its `WHERE` equalities, to values ArcadeDB can look up
(not read from the node itself, not `rand()`, a clock, a pattern or a subquery), everywhere the query
gives that variable that label;
`MCP_GRAPH_QUERY_INFER_INDEX_LOOKUPS=false` treats it as a scan instead.

ArcadeDB's estimates also ignore a `LIMIT`. Seizu sizes a scan that streams straight into a `LIMIT`
by that `LIMIT`, so a plain `MATCH (n:Big) RETURN n LIMIT 5` over a large label is allowed on both
engines; the [backend settings](backend.md) say which queries this covers.
`MCP_GRAPH_QUERY_LIMIT_BOUNDS_SCANS=false` sizes every scan by its whole label instead.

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

### Error messages in ArcadeDB's production mode

In production mode, which the [security guide](security.md#server-mode-and-error-messages)
recommends, ArcadeDB answers every failed query with "The request failed. Check the server log for
the details" and keeps only the error's status code. In its place, Seizu reports the kind of error that
code names, such as "The query is not valid Cypher, or calls a function the database lacks", in the
query console, query generation, the chat agent, and tool and scheduled query validation. The full
message is in ArcadeDB's server log.

Whenever the database cannot plan a query, on either engine, the validator also reports what it can
tell from the query's text, as warnings:

- a bracket, string, comment or backtick left open, or a bracket closed by the wrong one, with its
  line and column;
- a function the server does not list in `SHOW FUNCTIONS`;
- a label, relationship type or property key the graph does not have, where the query uses it in a
  pattern, a label test or a pattern's property map, or reads it from a variable a pattern binds,
  with the closest names the graph does have.

Names are checked against the labels, relationship types and functions Seizu caches for
`GRAPH_SCHEMA_CACHE_TTL_SECONDS`, and nothing from the query is run. Property keys are checked only
while the full schema is cached, as it is after query generation or a schema request, because reading
them can read every node. They cover common mistakes, not
every error: an undefined variable, a misplaced clause or a type error still shows only its kind. Query generation's repair
step and the chat agent get the same warnings.

## Running ArcadeDB securely

The [security guide](security.md) covers ArcadeDB's users and permissions, the settings to change
from their defaults, and what a read-only user can still see.

## In the dev stack

The dev stack's `neo4j` service can run either engine, on the same name and Bolt port:

```bash
make arcadedb        # ArcadeDB, locked down as the security guide describes
make neo4j_current   # Neo4j 5.26
make neo4j_latest    # the newest Neo4j tested
make down && make up
```

Each target sets `COMPOSE_FILE` and `GRAPH_DB_ENGINE` in `.env`. `make arcadedb` also generates a
password for each service's user into `.env` (once), and writes their hashes to
`.compose/arcadedb/config/server-users.jsonl`, reading the passwords as Compose does. The targets
keep `.env` and `.env.bak` readable by their owner only. Neo4j runs without authentication in dev and ignores
them. The dev ArcadeDB runs in test mode, so that its error messages reach you while you work on
Seizu. Each engine keeps its own volume, so switching loses no data; run the `make sync_*` targets to
fill a new one.

What each ArcadeDB user may do is in `.compose/arcadedb/config/server-groups.json`, which `make up`
copies from `.config/dev/arcadedb/` only once. When an update of Seizu changes the original, compare
the two, copy the changes, and restart with `make down && make up`.

`make test_graph_live` runs the validator's and the per-engine integration tests against whichever
engine is selected. CI runs them on Neo4j 5.26, the newest Neo4j tested, and ArcadeDB. The tests that
check what graph sync's and cartography's users may do get those users from
`docker-compose.graph-tests.yml`, which the target adds for that run only; the `seizu` service is
never given them.
