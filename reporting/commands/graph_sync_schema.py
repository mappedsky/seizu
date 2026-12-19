"""Print the Cypher that creates graph sync's constraints and indexes.

Usage::

    python -m reporting.commands.graph_sync_schema | cypher-shell -u <admin> -p <password>

For deployments that set ``GRAPH_SYNC_MANAGE_SCHEMA=false`` because graph sync's
graph user has no schema privilege. The statements are those for
``GRAPH_DB_ENGINE``; pass ``--engine neo4j`` or ``--engine arcadedb`` to print
another engine's. Every statement is idempotent (``IF NOT EXISTS``), so it is
safe to run again after an upgrade.
"""

import argparse
import sys

from reporting.services.graph_engine import GraphEngine, configured_engine
from reporting.services.graph_sync.graph import schema_statements


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--engine", choices=[engine.value for engine in GraphEngine], default=None)
    args = parser.parse_args(argv)
    engine = GraphEngine(args.engine) if args.engine else configured_engine()
    for statement in schema_statements(engine):
        sys.stdout.write(f"{statement};\n")


if __name__ == "__main__":
    main()
