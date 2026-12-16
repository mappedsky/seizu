# Workflow decisions (`WF`)

Decisions behind the Temporal pipelines, the cartography sync worker, and CVE
dependency remediation. For configuration, see
[built-in workflows](../../install/built-in-workflows.md),
[CVE remediation](../../install/cve-remediation.md) and
[cartography sync](../../install/cartography-sync.md).

Primary code: `reporting/temporal_workflows/`, `cartography_sync/`,
`reporting/services/sandbox_remediation.py`,
`reporting/services/sandbox_agent.py`, `reporting/services/github_checks.py`,
`reporting/services/remediation_tracking.py`.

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
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

wf/*
```
