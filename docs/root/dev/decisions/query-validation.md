# Query validation decisions (`QV`)

Decisions behind the Cypher validator. For the flow itself, the allowlist, and
the test workflow, see [query validation](../query-validation.md).

Primary code: `reporting/services/query_validator.py`,
`tests/unit/reporting/services/query_validator_test.py`,
`tests/data/query-fuzzing.csv`.

<!-- decision-index:qv -->
| ID | Decision |
|----|----------|
| [QV-001](qv/qv-001.md) | Errors block, warnings never do |
| [QV-002](qv/qv-002.md) | Procedures are allowlisted, not denylisted |
| [QV-003](qv/qv-003.md) | The guard scans three forms of the query, and comments are checked two-sided |
| [QV-004](qv/qv-004.md) | Every attack vector tried is recorded, including the ones that were already blocked |
| [QV-005](qv/qv-005.md) | The generic MCP query reuses validation's plan and rejects risky scans |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

qv/*
```
