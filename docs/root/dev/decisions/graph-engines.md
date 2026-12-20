# Graph engine decisions (`GE`)

Decisions behind running Seizu on more than one Bolt graph database: Neo4j,
or ArcadeDB through its Bolt plugin. For configuration, see
[graph engines](../../install/graph-engines.md).

Primary code: `reporting/services/graph_engine.py`,
`reporting/services/reporting_neo4j.py`, `reporting/services/graph_sync/graph.py`,
`docker-compose.arcadedb.yml`, `scripts/dev_graph_engine.py`,
`.config/dev/arcadedb/`.

<!-- decision-index:ge -->
| ID | Decision |
|----|----------|
| [GE-001](ge/ge-001.md) | The engine is a setting, checked against the server, never inferred from it |
| [GE-002](ge/ge-002.md) | Results identify nodes and relationships by element id |
| [GE-003](ge/ge-003.md) | Plans are read per engine; what the server does not say is derived |
| [GE-004](ge/ge-004.md) | Graph sync creates relationship types on Neo4j only |
| [GE-005](ge/ge-005.md) | The dev ArcadeDB gives each service its own user, from hashed files, in test mode |
| [GE-006](ge/ge-006.md) | The query guard sizes a cartesian product by its scans and reads ArcadeDB's hidden lookups back in |
| [GE-007](ge/ge-007.md) | ArcadeDB runs in production mode; Seizu explains a withheld error by its code and the query's text |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

ge/*
```
