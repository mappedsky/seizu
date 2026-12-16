# AUTH-003 — Optional local services reuse Authentik without reusing Seizu's client — superseded by AUTH-004

The local external MCP proxy was Obot, with its own
confidential Authentik client, and `make external_mcp_login` stored a
single-user proxy bearer in `.env`. Pomerium replaced Obot, and Seizu's own
`user_oauth` client replaced the login script; the separate-client principle
carries forward.
