---
name: check-gateway-identity
description: Report which upstream user and grant a per-user MCP gateway call was authorized
  with. Use to confirm a gateway connection works and that calls carry the requester's own
  delegated identity rather than a shared one.
allowed-tools: mcp__whoami__whoami
---
Call `ext__whoami__whoami` once. It takes no arguments.

The result is JSON describing the call as the upstream server saw it:

- `route` — which gateway route carried the call.
- `upstream_user` — `sub`, `email` and `preferred_username` of the identity the
  upstream accepted. This is the answer to "who does the gateway say I am".
- `grant.client` — the OAuth client the upstream token was issued to.
- `grant.jti_sha256` — a short digest identifying that token. Two calls showing the
  same digest used the same token; a different digest means it was refreshed.
- `grant.issued_at` / `grant.expires_at` — Unix timestamps; give them as UTC times.

Report the upstream user, the client, the token digest and its expiry, in a few lines.
Do not call the tool again to "confirm" unless the requester asks to compare tokens.

If the call fails with an authorization error, say that the whoami gateway needs to
be connected or reconnected on Chat Connections, and stop. Never suggest another
credential or a workaround.
