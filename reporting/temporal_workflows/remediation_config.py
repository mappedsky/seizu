"""Activity config surface for the cve_dependency_remediation workflow.

Renders the activity's own UI fields, validates a submitted config, and reads
them for the workflow input. The open-vulnerability query is Cypher a workflow
editor supplies: it is validated read-only on save
(``WorkflowSpec.cypher_config_fields``) and again before every run.
"""

from typing import Any

from reporting.schema.report_config import ActionConfigFieldDef

OPEN_VULNERABILITIES_CYPHER_FIELD = "open_vulnerabilities_cypher"

#: The query a remediation activity uses when its config does not set one:
#: counts the open ``SecurityIssue`` nodes cartography's GitHub module syncs.
DEFAULT_OPEN_VULNERABILITIES_CYPHER = (
    "MATCH (r:GitHubRepository) WHERE toLower(r.fullname) = toLower($repo)\n"
    "OPTIONAL MATCH (r)-[:FOUND_IN]-(s:SecurityIssue {state: 'open'})\n"
    "WHERE toLower(s.dependency_package_name) = toLower($package)\n"
    "  AND ($ecosystem = '' OR toLower(coalesce(s.dependency_package_ecosystem, '')) = toLower($ecosystem))\n"
    "RETURN count(s) AS open_vulnerabilities"
)

_MAX_CYPHER_CHARS = 20000


def config_fields() -> list[ActionConfigFieldDef]:
    return [
        ActionConfigFieldDef(
            name=OPEN_VULNERABILITIES_CYPHER_FIELD,
            label="Open vulnerabilities query",
            type="text",
            required=False,
            default=DEFAULT_OPEN_VULNERABILITIES_CYPHER,
            description=(
                "Read-only Cypher deciding whether an open remediation pull request is"
                " still needed. Receives $repo (owner/name), $package and $ecosystem"
                " ('' when unknown) and returns one row whose first value is a count of"
                " open vulnerabilities, or a boolean. 0 or false closes the pull request"
                " as no longer needed; no row or an error leaves it open. Empty never"
                " closes pull requests this way."
            ),
        ),
    ]


def config_error(action_config: dict[str, Any]) -> str | None:
    value = action_config.get(OPEN_VULNERABILITIES_CYPHER_FIELD)
    if value is None:
        return None
    if not isinstance(value, str):
        return f"{OPEN_VULNERABILITIES_CYPHER_FIELD} must be a string"
    if len(value) > _MAX_CYPHER_CHARS:
        return f"{OPEN_VULNERABILITIES_CYPHER_FIELD} must be at most {_MAX_CYPHER_CHARS} characters"
    return None


def open_vulnerabilities_cypher(action_config: dict[str, Any]) -> str:
    """The activity's query: the default when unset, ``""`` when set empty."""
    value = action_config.get(OPEN_VULNERABILITIES_CYPHER_FIELD)
    if value is None:
        return DEFAULT_OPEN_VULNERABILITIES_CYPHER
    return str(value).strip()
