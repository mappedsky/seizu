# Report store decisions (`STO`)

Decisions about how reports, versions and related entities are persisted, and
how stored secrets are encrypted. For database configuration see the
[backend install docs](../../install/backend.md); for breaking migrations see
the [upgrade guide](../../install/upgrading.md); for KMS see
[KMS](../../install/kms.md).

Primary code: `reporting/services/report_store/`,
`reporting/services/token_vault.py`, `reporting/services/encryption.py`.

<!-- decision-index:sto -->
| ID | Decision |
|----|----------|
| [STO-001](sto/sto-001.md) | The persistence backend is selected behind `get_store()` — superseded by STO-005 |
| [STO-002](sto/sto-002.md) | DynamoDB report-list records duplicate report metadata — superseded by STO-005 |
| [STO-003](sto/sto-003.md) | The DynamoDB spaces index is optional — superseded by STO-005 |
| [STO-004](sto/sto-004.md) | Alembic is the sole startup schema owner |
| [STO-005](sto/sto-005.md) | PostgreSQL is the only application and checkpoint store |
| [STO-006](sto/sto-006.md) | Plugin packages are immutable revisions over content-addressed blobs |
| [STO-007](sto/sto-007.md) | Plugin seeds reference packages beside the YAML configuration |
| [STO-008](sto/sto-008.md) | Legacy skillset projection is single-writer at startup — superseded by STO-022 |
| [STO-009](sto/sto-009.md) | Production skillsets cut over through an explicit same-ID package — superseded by STO-022 |
| [STO-010](sto/sto-010.md) | Plugin edits are staged in the client and published as one package |
| [STO-011](sto/sto-011.md) | Model profiles are versioned records with one enabled default |
| [STO-012](sto/sto-012.md) | Application identifiers are UUIDv7 strings |
| [STO-013](sto/sto-013.md) | Gateway connection records are observations, not credentials |
| [STO-014](sto/sto-014.md) | Elicitation groups are claimed together and bounded per owner thread |
| [STO-015](sto/sto-015.md) | Delegated grants are encrypted with their own key, behind a swappable cipher |
| [STO-016](sto/sto-016.md) | Seizu's dynamic client registrations are stored encrypted, one per issuer and redirect URI |
| [STO-017](sto/sto-017.md) | KMS seals each value under its own data key, with a context that names only purpose and deployment |
| [STO-018](sto/sto-018.md) | Report search is PostgreSQL full text, filtered by the caller's access |
| [STO-019](sto/sto-019.md) | Search terms stay out of URLs and logs |
| [STO-020](sto/sto-020.md) | Searching records other than reports |
| [STO-021](sto/sto-021.md) | Search vectors are filled and indexed by a background task, and autocomplete is one bounded statement |
| [STO-022](sto/sto-022.md) | A skill is stored once, in its package |
| [STO-023](sto/sto-023.md) | Console history is grouped into queries the client names |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

sto/*
```
