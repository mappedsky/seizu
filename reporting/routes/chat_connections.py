"""Owner-scoped external gateway connections: status, checks, and user_oauth connect flow."""

import logging
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response
from fastapi.responses import RedirectResponse

from reporting import settings
from reporting.authnz import CurrentUser, require_permission
from reporting.authnz.permissions import Permission
from reporting.schema.external_mcp import (
    ExternalMCPAuthMode,
    ExternalMCPAuthorizationStart,
    ExternalMCPConnection,
    ExternalMCPConnectionsResponse,
    ExternalMCPProxy,
)
from reporting.services import external_mcp, external_mcp_connections, external_mcp_oauth, oauth_state_cookie

logger = logging.getLogger(__name__)

router = APIRouter()

_CONNECTIONS_PAGE = "/app/chat/connections"
_APP_PREFIX = "/app/"


def _return_path(value: str | None) -> str | None:
    """A same-origin page inside the app to come back to, or None.

    Anything else -- another origin, an API path, a malformed value -- is
    dropped rather than refused, and the callback falls back to Chat
    Connections.
    """
    if value and oauth_state_cookie.is_safe_return_to(value) and value.startswith(_APP_PREFIX):
        return value
    return None


def _with_query(path: str, query: dict[str, str]) -> str:
    """``path`` with ``query`` added to whatever query it already carries."""
    parts = urlsplit(path)
    combined = "&".join(part for part in (parts.query, urlencode(query)) if part)
    return urlunsplit(("", "", parts.path, combined, ""))


def _per_user_proxy(proxy_name: str) -> ExternalMCPProxy:
    proxy = next(
        (p for p in settings.MCP_EXTERNAL_PROXIES if p.name == proxy_name and p.enabled and p.per_user),
        None,
    )
    if proxy is None:
        raise HTTPException(status_code=404, detail="Connection not found")
    return proxy


def _redirect_uri() -> str | None:
    """The configured callback address, or None when it is unset or unusable.

    Never derived from the request: the Host header is client-controlled, and
    this address is registered with the gateway and receives the code.
    """
    value = settings.MCP_EXTERNAL_OAUTH_REDIRECT_URI
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or not parts.path.endswith(external_mcp_oauth.CALLBACK_PATH)
    ):
        return None
    return value


def _connect_cookie_path() -> str:
    """The callback's browser-facing path, which a prefix-mounting proxy may lengthen."""
    redirect_uri = _redirect_uri()
    return urlsplit(redirect_uri).path if redirect_uri else external_mcp_oauth.CALLBACK_PATH


def _connectable_proxy(proxy_name: str) -> ExternalMCPProxy:
    proxy = _per_user_proxy(proxy_name)
    if proxy.auth_mode != ExternalMCPAuthMode.USER_OAUTH:
        raise HTTPException(status_code=404, detail="Connection not found")
    return proxy


@router.get("/api/v1/chat/connections", response_model=ExternalMCPConnectionsResponse)
async def list_connections(
    response: Response,
    current: CurrentUser = Depends(require_permission(Permission.CHAT_USE)),
) -> ExternalMCPConnectionsResponse:
    response.headers["Cache-Control"] = "private, no-store"
    return ExternalMCPConnectionsResponse(
        connections=await external_mcp_connections.list_connections(settings.MCP_EXTERNAL_PROXIES, current)
    )


@router.post("/api/v1/chat/connections/{proxy_name}/check", response_model=ExternalMCPConnection)
async def check_connection(
    proxy_name: str,
    response: Response,
    current: CurrentUser = Depends(require_permission(Permission.CHAT_USE)),
) -> ExternalMCPConnection:
    response.headers["Cache-Control"] = "private, no-store"
    proxy = _per_user_proxy(proxy_name)
    started_at = datetime.now(UTC).isoformat()
    await external_mcp.invalidate_discovery_cache(current, proxy.name)
    try:
        await external_mcp.list_proxy_tools(proxy, current)
    except external_mcp.ExternalMCPError:
        pass
    connection = (await external_mcp_connections.list_connections([proxy], current))[0]
    if connection.observed_at is None or connection.observed_at < started_at:
        raise HTTPException(status_code=503, detail="The connection check could not be saved. Try again.")
    return connection


@router.post("/api/v1/chat/connections/{proxy_name}/connect", response_model=ExternalMCPAuthorizationStart)
async def connect(
    proxy_name: str,
    response: Response,
    return_to: Annotated[str | None, Query()] = None,
    current: CurrentUser = Depends(require_permission(Permission.CHAT_USE)),
) -> ExternalMCPAuthorizationStart:
    """Start authorizing Seizu at a user_oauth gateway; the browser must follow the returned URL.

    ``return_to`` names the app page to come back to after a successful
    connection; without a usable one the browser returns to Chat Connections.
    """
    response.headers["Cache-Control"] = "private, no-store"
    proxy = _connectable_proxy(proxy_name)
    redirect_uri = _redirect_uri()
    if redirect_uri is None:
        logger.error(
            "MCP_EXTERNAL_OAUTH_REDIRECT_URI must be the absolute http(s) URL of %s to connect proxy %s",
            external_mcp_oauth.CALLBACK_PATH,
            proxy.name,
        )
        raise HTTPException(status_code=503, detail="Connections are not configured. Ask an administrator.")
    try:
        start = await external_mcp_oauth.begin_connect(proxy, current, redirect_uri, return_to=_return_path(return_to))
    except external_mcp_oauth.OAuthConnectError as exc:
        logger.warning("Cannot start connecting proxy %s: %s", proxy.name, exc)
        raise HTTPException(status_code=400, detail="This gateway cannot be connected. Ask an administrator.") from None
    except external_mcp_oauth.GatewayOAuthUnavailable as exc:
        logger.warning("Gateway authorization for proxy %s is unavailable: %s", proxy.name, exc)
        raise HTTPException(status_code=502, detail="The gateway is unavailable. Try again later.") from None
    except RuntimeError as exc:
        logger.error("Cannot start connecting proxy %s: %s", proxy.name, exc)
        raise HTTPException(status_code=503, detail="Connections are not configured. Ask an administrator.") from None
    # Binds the callback to this browser: an authorization response arriving
    # in a browser that did not start the connection is refused (AGT-060).
    response.set_cookie(
        key=external_mcp_oauth.CONNECT_COOKIE_NAME,
        value=start.cookie,
        max_age=external_mcp_oauth.CONNECT_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=settings.TALISMAN_FORCE_HTTPS,
        samesite="lax",
        path=_connect_cookie_path(),
    )
    return ExternalMCPAuthorizationStart(authorization_url=start.authorization_url)


@router.get(external_mcp_oauth.CALLBACK_PATH, name="external_mcp_oauth_callback", include_in_schema=False)
async def oauth_callback(
    code: str | None = None,
    state: str | None = None,
    iss: str | None = None,
    error: str | None = None,
    seizu_mcp_connect: str | None = Cookie(default=None),
) -> RedirectResponse:
    """Finish a connection in the browser that started it, then return to the page that started it.

    A failure always returns to Chat Connections, which explains it.
    """
    query: dict[str, str]
    destination = _CONNECTIONS_PAGE
    if error or not code:
        query = {"connect_error": "denied" if error == "access_denied" else "failed"}
    else:
        try:
            result = await external_mcp_oauth.complete_connect(
                seizu_mcp_connect, state=state or "", code=code, iss=iss, proxies=settings.MCP_EXTERNAL_PROXIES
            )
        except external_mcp_oauth.OAuthConnectError as exc:
            logger.warning("Connecting a gateway failed: %s", exc)
            query = {"connect_error": exc.code}
        except external_mcp_oauth.GatewayOAuthUnavailable as exc:
            logger.warning("Connecting a gateway failed: %s", exc)
            query = {"connect_error": "unavailable"}
        else:
            await external_mcp.invalidate_user_discovery_cache(result.user_id, result.proxy_name)
            # A new grant supersedes whatever was observed without one; the next
            # call through the gateway records what actually happens.
            proxy = next(p for p in settings.MCP_EXTERNAL_PROXIES if p.name == result.proxy_name)
            await external_mcp_connections.record(proxy, result.user_id, "connected")
            query = {"connected": result.proxy_name}
            # Re-validated: the cookie was sealed by this service, but a
            # destination is only ever a path inside the app.
            destination = _return_path(result.return_to) or _CONNECTIONS_PAGE
    redirect = RedirectResponse(_with_query(destination, query), status_code=303)
    redirect.headers["Cache-Control"] = "no-store"
    redirect.delete_cookie(
        key=external_mcp_oauth.CONNECT_COOKIE_NAME,
        path=_connect_cookie_path(),
        httponly=True,
        secure=settings.TALISMAN_FORCE_HTTPS,
        samesite="lax",
    )
    return redirect


@router.delete("/api/v1/chat/connections/{proxy_name}/grant", status_code=204)
async def disconnect(
    proxy_name: str,
    current: CurrentUser = Depends(require_permission(Permission.CHAT_USE)),
) -> Response:
    """Revoke and delete the user's grant for a user_oauth gateway."""
    proxy = _connectable_proxy(proxy_name)
    try:
        await external_mcp_oauth.disconnect(proxy, current)
    except RuntimeError as exc:
        logger.error("Cannot disconnect proxy %s: %s", proxy.name, exc)
        raise HTTPException(status_code=503, detail="Connections are not configured. Ask an administrator.") from None
    await external_mcp.invalidate_discovery_cache(current, proxy.name)
    await external_mcp_connections.observe(proxy, current, "authorization_required")
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})
