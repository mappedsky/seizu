# Workflow decisions (`WF`)

Decisions behind the Temporal pipelines, the cartography sync worker, CVE
dependency remediation, and graph sync. For configuration, see
[built-in workflows](../../install/built-in-workflows.md),
[CVE remediation](../../install/cve-remediation.md) and
[cartography sync](../../install/cartography-sync.md).

Primary code: `reporting/temporal_workflows/`,
`reporting/services/sandbox_remediation.py`,
`reporting/services/sandbox_agent.py`, `reporting/services/github_checks.py`,
`reporting/services/remediation_tracking.py`, `reporting/services/graph_sync/`.

<!-- decision-index:wf -->
| ID | Decision |
|----|----------|
| [WF-001](wf/wf-001.md) | Workflows are deterministic; all I/O lives in activities |
| [WF-002](wf/wf-002.md) | Code-defined workflows are top-level activity types |
| [WF-003](wf/wf-003.md) | The cartography registry is the security boundary |
| [WF-004](wf/wf-004.md) | One module per subprocess, with a fixed workflow ID as the mutex |
| [WF-005](wf/wf-005.md) | Remediation uses two sandboxes so the GitHub token never meets untrusted code |
| [WF-006](wf/wf-006.md) | CI watching and PR comments happen worker-side, never in the sandbox |
| [WF-007](wf/wf-007.md) | Remediation is enabled by configuration, not by a flag or a permission |
| [WF-008](wf/wf-008.md) | The proxy sandbox runs a hash-locked requirement set — partly superseded by WF-011 |
| [WF-009](wf/wf-009.md) | Remediation failures name the step they happened in |
| [WF-010](wf/wf-010.md) | Headless profile choices resolve in activities before workflow dispatch |
| [WF-011](wf/wf-011.md) | The agent's and the proxy's E2B templates are built outside Seizu, and required |
| [WF-012](wf/wf-012.md) | Remediation records its forks and PRs, and keeps one open PR per dependency |
| [WF-013](wf/wf-013.md) | A remediation PR is rebased only when merging needs it |
| [WF-014](wf/wf-014.md) | Moved base branches are found by polling, and a run hands its PR over when its watch ends |
| [WF-015](wf/wf-015.md) | Graph sync drains an outbox of identities and re-reads current state |
| [WF-016](wf/wf-016.md) | A dataset is synced only when an admin acknowledges who can read it |
| [WF-017](wf/wf-017.md) | Graph sync owns only `Seizu*` labels and `SEIZU_` relationships |
| [WF-018](wf/wf-018.md) | The graph gets metadata; report text stays in PostgreSQL |
| [WF-019](wf/wf-019.md) | Graph sync writes with its own Neo4j identity |
| [WF-020](wf/wf-020.md) | Graph sync nodes belong to an installation |
| [WF-021](wf/wf-021.md) | A remediation addresses the findings in its own repository |
| [WF-022](wf/wf-022.md) | Graph sync's Neo4j role is verified, and creates its relationship types up front |
| [WF-023](wf/wf-023.md) | Workers wait for Temporal rather than exit when it is unreachable |
| [WF-024](wf/wf-024.md) | Alternate cartography authentication is chosen by a run's params, and delegated user auth is unsupported |
| [WF-025](wf/wf-025.md) | Workflow plugins are entry points against a small versioned API, and an unusable one stops startup |
| [WF-026](wf/wf-026.md) | Cartography sync is a workflow plugin that its worker also installs |
| [WF-027](wf/wf-027.md) | The Trivy worker decides which registries are scanned and where reports go |
| [WF-028](wf/wf-028.md) | A workflow plugin's tables are its own, in Seizu's database, with their own Alembic history |
| [WF-029](wf/wf-029.md) | An image scanned recently is skipped, by digest, using records Seizu keeps |
| [WF-030](wf/wf-030.md) | An image due again is matched from its saved SBOM, and pulled again only now and then |
| [WF-031](wf/wf-031.md) | A workflow plugin declares what graph sync may copy from its tables, and Seizu writes it |
| [WF-032](wf/wf-032.md) | A name is resolved to one platform's image before anything else is decided about it |
| [WF-033](wf/wf-033.md) | A run's errors are read from its results when it is opened, not stored |
| [WF-034](wf/wf-034.md) | Rows dropped over a limit are errors of the run, unless the activity says it is intended |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

wf/*
```
