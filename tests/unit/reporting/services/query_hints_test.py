from unittest.mock import AsyncMock

import pytest

from reporting.services import query_hints, reporting_neo4j

LABELS = ["GitHubRepository", "GitHubOrganization", "CVE", "Dependency"]
TYPES = ["OWNER", "AFFECTS", "REQUIRES"]
KEYS = ["id", "name", "severity", "cvss_score", "archived"]
FUNCTIONS = ["toLower", "count", "collect", "size", "labels", "nodes", "date", "exists", "apoc.text.join"]


def _hints(query: str) -> list[str]:
    return query_hints.hints(query, labels=LABELS, relationship_types=TYPES, property_keys=KEYS, functions=FUNCTIONS)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (r:GitHubRepository)-[:OWNER]->(o:GitHubOrganization) WHERE r.archived = false RETURN r.name, o.name",
        "CALL db.labels() YIELD label RETURN label",
        "MATCH (n:CVE) WHERE EXISTS { MATCH (n)-[:AFFECTS]->(:Dependency) } RETURN n.id",
        "MATCH (n:CVE) RETURN date().year, any(x IN [1] WHERE x = 1), count { (n)--() }",
        "WITH {a: 1} AS m UNWIND [1, 2] AS i RETURN m.a, i, CASE WHEN i > 1 THEN 'x' ELSE 'y' END",
        "MATCH (n:CVE|Dependency)-[:AFFECTS|:REQUIRES]->(m) RETURN n",
        "MATCH p = (a:CVE)-[r:AFFECTS*1..3]-(b) WHERE all(x IN nodes(p) WHERE x.id IS NOT NULL) "
        "RETURN apoc.text.join([a.id], ',')",
        "MATCH (n:CVE) RETURN n {.name, score: n.cvss_score, other: 1}",
        "MATCH (n:CVE) WHERE n.name = 'a (b' // a comment with :Nope and nope(\nRETURN n",
        "MATCH (n:CVE) RETURN [x IN labels(n) WHERE x STARTS WITH 'C' | x.whatever]",
        "MATCH (n:`CVE`)-[`AFFECTS`]-(m) RETURN n.`severity`",
        "RETURN 1.5 + $p, $p.x, [1, 2][0..1]",
    ],
)
def test_a_query_with_known_names_has_no_hints(query):
    assert _hints(query) == []


def test_unknown_names_are_named_with_the_closest_known_ones():
    assert _hints("MATCH (r:GithubRepository)-[:OWNS]->(o) RETURN r.nmae") == [
        "No label `GithubRepository` in this graph; did you mean `GitHubRepository`?",
        "No relationship type `OWNS` in this graph; did you mean `OWNER`?",
        "No property `nmae` in this graph; did you mean `name`?",
    ]


def test_names_differing_only_in_case_are_suggested_as_the_right_case():
    assert _hints("MATCH (n:cve) RETURN n.Name") == [
        "No label `cve` in this graph; did you mean `CVE`?",
        "No property `Name` in this graph; did you mean `name`?",
    ]


def test_an_unknown_function_is_named_but_function_case_does_not_matter():
    assert _hints("MATCH (c:CVE) WHERE toLowerCase(c.severity) = TOLOWER('x') RETURN COUNT(c)") == [
        "No function `toLowerCase` on this database; did you mean `toLower`?"
    ]


def test_a_namespaced_function_is_checked_whole_and_a_procedure_not_at_all():
    assert _hints("CALL no.such.proc() YIELD x RETURN apoc.text.joins(x)") == [
        "No function `apoc.text.joins` on this database; did you mean `apoc.text.join`?"
    ]


def test_a_pattern_property_map_and_label_predicates_are_checked():
    assert _hints("MATCH (c:CVE {severity: 'HIGH', cvss: 9}) WHERE c:Vuln RETURN [x IN [c] WHERE x:Risk | x]") == [
        "No label `Vuln` in this graph.",
        "No label `Risk` in this graph.",
        "No property `cvss` in this graph.",
    ]


def test_properties_of_names_no_pattern_binds_are_not_checked():
    # m is a map and i a number: their keys are not the graph's.
    assert _hints("WITH {nope: 1} AS m UNWIND [1] AS i MATCH (n:CVE) RETURN m.nope, n.nope") == [
        "No property `nope` in this graph."
    ]


@pytest.mark.parametrize(
    ("query", "hint"),
    [
        ("MATCH (n:CVE RETURN n", "The `(` at line 1, column 7 is never closed."),
        ("MATCH (n:CVE) RETURN n.id ORDER BY n.id) LIMIT 5", "The `)` at line 1, column 40 closes nothing."),
        ("MATCH (n:CVE]\nRETURN n", "The `]` at line 1, column 13 does not match the `(` at line 1, column 7."),
        ("MATCH (n)\nWHERE n.name = 'x RETURN n", "The string opened at line 2, column 16 is never closed."),
        ("MATCH (n) /* note\nRETURN n", "The comment opened at line 1, column 11 is never closed."),
        ("MATCH (n:`CVE) RETURN n", "The backtick at line 1, column 10 is never closed."),
    ],
)
def test_an_unclosed_or_mismatched_bracket_string_or_comment_is_located(query, hint):
    assert _hints(query)[0] == hint


def test_a_kind_of_name_with_nothing_to_check_against_is_not_checked():
    assert query_hints.hints("MATCH (n:Anything)-[:ANY]->(m) RETURN n.any, nope(1)") == []


def test_hints_stop_at_the_cap():
    query = "MATCH " + ", ".join(f"(n{i}:Missing{i})" for i in range(30)) + " RETURN 1"
    assert len(_hints(query)) == query_hints._MAX_HINTS


async def test_hints_for_checks_property_keys_from_a_cached_schema(mocker):
    mocker.patch.object(
        reporting_neo4j,
        "cached_graph_schema",
        return_value={"labels": LABELS, "relationship_types": TYPES, "property_keys": KEYS},
    )
    names = mocker.patch.object(reporting_neo4j, "fetch_label_and_type_names", AsyncMock())
    mocker.patch.object(reporting_neo4j, "fetch_function_names", AsyncMock(return_value=frozenset(FUNCTIONS)))
    assert await query_hints.hints_for("MATCH (n:Cve) RETURN bogus(n), n.nmae") == [
        "No function `bogus` on this database.",
        "No label `Cve` in this graph; did you mean `CVE`?",
        "No property `nmae` in this graph; did you mean `name`?",
    ]
    names.assert_not_awaited()


async def test_hints_for_never_reads_property_keys_to_explain_a_query(mocker):
    mocker.patch.object(reporting_neo4j, "cached_graph_schema", return_value=None)
    full_schema = mocker.patch.object(reporting_neo4j, "fetch_graph_schema", AsyncMock())
    mocker.patch.object(
        reporting_neo4j,
        "fetch_label_and_type_names",
        AsyncMock(return_value={"labels": LABELS, "relationship_types": TYPES}),
    )
    mocker.patch.object(reporting_neo4j, "fetch_function_names", AsyncMock(return_value=frozenset(FUNCTIONS)))
    assert await query_hints.hints_for("MATCH (n:Cve) RETURN n.nmae") == [
        "No label `Cve` in this graph; did you mean `CVE`?"
    ]
    full_schema.assert_not_awaited()


async def test_hints_for_checks_what_it_can_when_the_server_cannot_say(mocker):
    mocker.patch.object(reporting_neo4j, "cached_graph_schema", return_value=None)
    mocker.patch.object(reporting_neo4j, "fetch_label_and_type_names", AsyncMock(side_effect=RuntimeError("down")))
    mocker.patch.object(reporting_neo4j, "fetch_function_names", AsyncMock(side_effect=RuntimeError("down")))
    assert await query_hints.hints_for("MATCH (n:Cve RETURN nope(n)") == [
        "The `(` at line 1, column 7 is never closed."
    ]
