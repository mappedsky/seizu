# AUTH-004 — The local MCP gateway is Pomerium, with its own Authentik clients

**Applies to:** `.config/dev/external-mcp-gateway/`,
`.config/dev/authentik/blueprints/external-mcp-gateway.yaml`, the `external-mcp`
Compose profile

**What it is:** Pomerium Core fronts every dev MCP server.

- **Its own Authentik clients.** It signs users in through
  `seizu-external-mcp-gateway`, and the whoami route's upstream grant uses
  `seizu-external-mcp-whoami`. Both are confidential clients separate from
  Seizu's public PKCE/device client, in the same tenant, so sign-in is still one
  SSO session.
- **`localhost:9000` through a forwarder.** Like the backend (AUTH-002), the
  gateway container reaches Authentik as `localhost:9000` through a supervised
  socat forwarder. That is why its image copies Pomerium's distroless binary
  onto Debian.
- **Its own CA.** Pomerium v0.34.2 builds its MCP metadata URLs with a fixed
  `https` scheme (`internal/mcp/handler_metadata.go`). With `insecure_server`
  on `http://localhost:8450-8454` it still advertised
  `https://localhost:8451` as issuer and endpoints, which Seizu rejects as
  another origin and the browser cannot reach. So the gateway serves HTTPS from
  a CA it generates. Seizu trusts that CA through `MCP_EXTERNAL_CA_FILE`.
- **Browsers accept the warning; they never trust the CA.** A trusted root is a
  standing risk on the developer's machine, beyond this project, and the browser
  reaches the gateway only while connecting an account. So the docs ask users
  to accept the certificate warning on those visits, and nothing installs the
  CA into a browser or system store.
- **A CA that vouches for nothing else.** Seizu does trust it, for external MCP
  traffic. It is name-constrained to `localhost.pomerium.io` (IP addresses
  excluded), and its key is generated outside the bind mount and deleted once
  the server certificate is signed. OpenSSL and NSS both rejected an
  out-of-scope certificate from a CA built this way. The cost: nothing can renew
  the certificate, so it is replaced together with the CA near expiry.

**Why Pomerium:** among the open-source gateways evaluated in #312, it is the
one that acts as its own MCP OAuth server, with 365-day client-bound refresh
tokens. It also stores per-user upstream grants by user ID and exposes
per-route connection status. Running it locally means dev exercises the same
`user_oauth` path as production.

**Why the gateway client's refresh token is not rotated on every use:** every
route a user connects in one sign-in carries a copy of it. Authentik's default
revokes that copy at the first route's refresh and strands the rest (AGT-060).
The blueprint therefore sets a 365-day lifetime and a seven-day renewal
threshold.

**Don't:**
- point the gateway at `authentik-server:9000` (AUTH-001);
- reuse Seizu's client for the gateway;
- set the gateway client's `refresh_token_threshold` back to `seconds=0`.
