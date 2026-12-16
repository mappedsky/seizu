# AUTH-002 — The dev stack reaches Authentik only as `localhost:9000`

**Applies to:** `scripts/dev_oidc_loopback.py`, `scripts/dev_entrypoint.sh`

The backend container runs a stdlib forwarder on its own loopback `:9000` to
`authentik-server:9000` (`DEV_OIDC_LOOPBACK_TARGET`), so discovery and token
exchange use the URL the browser, MCP clients and CLI use;
`OIDC_INTERNAL_AUTHORITY` is unset in dev and `JWKS_URL` points at
`localhost:9000`.

**Why:** Authentik has no fixed-issuer setting — `iss` and every endpoint
follow the request `Host` — so a second hostname forks one login into two users
(AUTH-001), which made MCP-initiated confirmations unopenable from the dev
browser. This is split-horizon DNS in miniature, as production solves it.

**Supervised, and gated.** `dev_entrypoint.sh` supervises forwarder and gunicorn
together (whichever exits takes the container down; SIGTERM is forwarded), or a
dead forwarder leaves a healthy-looking container with auth broken. Because
that ties the container's life to the forwarder, it runs only under
`DEVELOPMENT_ONLY_REQUIRE_AUTH` (parsed as `bool_env` does).

**Rejected:**

- **Spoofing `Host` on OIDC calls:** over HTTPS it needs a certificate for one name and SNI for the other, and `Host`-routing proxies may answer 421.
- **A name resolving to `127.0.0.1` (`idp.localtest.me`) plus a network alias:** the issuer includes the port, so a quickstart forwarding a different port re-forks it, and first run depends on public DNS (fails offline and under rebinding protection).
- **A `socat` sidecar sharing the backend's namespace** (the original): after the backend is recreated (the chat harness does this routinely) the sidecar reports `running` while attached to the dead namespace, and discovery gets connection refused.

**Don't:** add a second hostname for Authentik to the dev config, even "just for
the backend". Binding both `127.0.0.1` and `::1` is load-bearing: `localhost`
resolves to `::1` first in the container.
