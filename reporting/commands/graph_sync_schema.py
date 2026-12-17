"""Print the Cypher that creates graph sync's constraints and indexes.

Usage::

    python -m reporting.commands.graph_sync_schema | cypher-shell -u <admin> -p <password>

For deployments that set ``GRAPH_SYNC_MANAGE_SCHEMA=false`` because graph sync's
Neo4j user has no schema privilege. Every statement is idempotent
(``IF NOT EXISTS``), so it is safe to run again after an upgrade.
"""

import sys

from reporting.services.graph_sync.graph import SCHEMA_STATEMENTS


def main() -> None:
    for statement in SCHEMA_STATEMENTS:
        sys.stdout.write(f"{statement};\n")


if __name__ == "__main__":
    main()
