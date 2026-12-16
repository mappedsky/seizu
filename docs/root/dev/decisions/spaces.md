# Spaces decisions (`SPC`)

Decisions behind spaces, sub-spaces and the overview pointer. For usage and
configuration, see the [spaces install docs](../../install/spaces.md).

Primary code: `reporting/schema/space_config.py`,
`reporting/services/spaces.py`, `reporting/routes/spaces.py`,
`reporting/services/report_store/`.

<!-- decision-index:spc -->
| ID | Decision |
|----|----------|
| [SPC-001](spc/spc-001.md) | Spaces are flat records with no version history and no access scope |
| [SPC-002](spc/spc-002.md) | A report filed in a space is public, enforced in the store |
| [SPC-003](spc/spc-003.md) | Membership is unversioned parent metadata |
| [SPC-004](spc/spc-004.md) | The overview is a lazily resolved nullable pointer |
| [SPC-005](spc/spc-005.md) | `delete_space` returns a result type, not a bool |
| [SPC-006](spc/spc-006.md) | Every mutating space tool in chat is confirmation-gated |
| [SPC-007](spc/spc-007.md) | YAML matches spaces by name, and an omitted `space` never unfiles |
| [SPC-008](spc/spc-008.md) | Sub-space order is a stored position, replaced as a whole list |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

spc/*
```
