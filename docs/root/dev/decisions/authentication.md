# Authentication decisions (`AUTH`)

Decisions behind identity resolution and the OIDC configuration guards. For
configuration, see the [security guidance](../../install/security.md) and the
[backend settings reference](../../install/backend.md).

Primary code: `reporting/authnz/__init__.py`, `reporting/services/oauth_client.py`,
`reporting/routes/auth.py`.

<!-- decision-index:auth -->
| ID | Decision |
|----|----------|
| [AUTH-001](auth/auth-001.md) | A split-hostname issuer mismatch is reported, never reconciled |
| [AUTH-002](auth/auth-002.md) | The dev stack reaches Authentik only as `localhost:9000` |
| [AUTH-003](auth/auth-003.md) | Optional local services reuse Authentik without reusing Seizu's client — superseded by AUTH-004 |
| [AUTH-004](auth/auth-004.md) | The local MCP gateway is Pomerium, with its own Authentik clients |
| [AUTH-005](auth/auth-005.md) | An expired session is announced over the page, not navigated away from |
| [AUTH-006](auth/auth-006.md) | A login the callback cannot match ends on a page, not in a retry |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

auth/*
```
