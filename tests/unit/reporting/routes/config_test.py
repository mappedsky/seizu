from httpx import ASGITransport, AsyncClient

from reporting.settings import ExternalPluginURLMatchMode
from tests.unit.cached_app import cached_app


def _make_app():
    return cached_app()


async def test_config(mocker):
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    assert ret.status_code == 200
    ret_json = ret.json()
    assert "auth_required" in ret_json
    assert ret_json["config"] == {}
    assert "reports" not in ret_json["config"].keys()
    assert "dashboard" not in ret_json["config"].keys()
    assert "schema" not in ret_json


async def test_config_features_chat_disabled_by_default(mocker):
    mocker.patch("reporting.settings.CHAT_ENABLED", False)
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    assert ret.json()["features"]["chat"] is False


async def test_config_features_chat_connections_requires_a_user_authorized_proxy(mocker):
    from reporting.schema.external_mcp import ExternalMCPProxy, ExternalMCPUserAuthorization

    mocker.patch("reporting.settings.CHAT_ENABLED", True)
    shared = ExternalMCPProxy(name="shared", url="https://gateway.test/mcp")
    mocker.patch("reporting.settings.MCP_EXTERNAL_PROXIES", [])
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/config")).json()["features"]["chat_connections"] is False

    # A shared-token proxy has no per-user status to show either.
    mocker.patch("reporting.settings.MCP_EXTERNAL_PROXIES", [shared])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/config")).json()["features"]["chat_connections"] is False

    per_user = ExternalMCPProxy(
        name="gateway",
        url="https://gateway.test/mcp",
        user_authorization=ExternalMCPUserAuthorization(reauthorize_url="https://gateway.test/accounts"),
    )
    mocker.patch("reporting.settings.MCP_EXTERNAL_PROXIES", [per_user])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/config")).json()["features"]["chat_connections"] is True


async def test_config_serves_workflow_activity_types(mocker):
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    config = ret.json()
    # The superseded workflow dispatcher sub-type is gone; code-defined
    # workflows are top-level activity types.
    assert config["scheduled_query_action_dependent_schemas"] == {}
    assert "workflow" not in config["workflow_activity_types"]
    assert "temporal" not in config["scheduled_query_action_types"]
    for name in ("cve_repo_report", "cve_dependency_remediation", "agent_chat"):
        assert name in config["workflow_activity_types"]
    definitions = config["workflow_activity_definitions"]
    assert definitions["cve_repo_report"]["input_required"] is True
    repo_report_fields = {f["name"] for f in definitions["cve_repo_report"]["config_fields"]}
    assert {"max_rows", "query_return_attribute"} <= repo_report_fields
    assert definitions["agent_chat"]["input_required"] is False
    assert definitions["agent_chat"]["output_schema"]["type"] == "object"


async def test_config_features_reflect_chat_enabled(mocker):
    mocker.patch("reporting.settings.CHAT_ENABLED", True)
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    assert ret.json()["features"]["chat"] is True
    assert ret.json()["features"]["query_generation"] is True


async def test_config_features_query_generation_needs_its_own_switch(mocker):
    mocker.patch("reporting.settings.CHAT_ENABLED", True)
    mocker.patch("reporting.settings.QUERY_GENERATION_ENABLED", False)
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    assert ret.json()["features"]["query_generation"] is False


async def test_config_auth_required_true(mocker):
    mocker.patch("reporting.settings.DEVELOPMENT_ONLY_REQUIRE_AUTH", True)
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    assert ret.json()["auth_required"] is True


async def test_config_auth_required_false(mocker):
    mocker.patch("reporting.settings.DEVELOPMENT_ONLY_REQUIRE_AUTH", False)
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    assert ret.json()["auth_required"] is False


async def test_config_oidc_included_when_auth_required(mocker):
    mocker.patch("reporting.settings.DEVELOPMENT_ONLY_REQUIRE_AUTH", True)
    mocker.patch("reporting.settings.OIDC_AUTHORITY", "https://idp.example.com/o/app")
    mocker.patch("reporting.settings.OIDC_CLIENT_ID", "myapp")
    mocker.patch(
        "reporting.settings.OIDC_REDIRECT_URI",
        "https://app.example.com/auth/callback",
    )
    mocker.patch("reporting.settings.OIDC_SCOPE", "openid email")
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    oidc = ret.json()["oidc"]
    assert oidc["authority"] == "https://idp.example.com/o/app"
    assert oidc["client_id"] == "myapp"
    assert oidc["redirect_uri"] == "https://app.example.com/auth/callback"
    assert oidc["scope"] == "openid email"


async def test_config_oidc_included_when_auth_not_required(mocker):
    """oidc config is returned regardless of auth_required so the frontend
    can self-configure even in no-auth dev mode."""
    mocker.patch("reporting.settings.DEVELOPMENT_ONLY_REQUIRE_AUTH", False)
    mocker.patch("reporting.settings.OIDC_AUTHORITY", "https://idp.example.com/o/app")
    mocker.patch("reporting.settings.OIDC_CLIENT_ID", "myapp")
    mocker.patch(
        "reporting.settings.OIDC_REDIRECT_URI",
        "https://app.example.com/auth/callback",
    )
    mocker.patch("reporting.settings.OIDC_SCOPE", "openid email")
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    assert ret.json()["oidc"]["authority"] == "https://idp.example.com/o/app"


async def test_config_oidc_null_when_authority_not_configured(mocker):
    mocker.patch("reporting.settings.DEVELOPMENT_ONLY_REQUIRE_AUTH", True)
    mocker.patch("reporting.settings.OIDC_AUTHORITY", "")
    app = _make_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/api/v1/config")
    assert ret.json()["oidc"] is None


# ---------------------------------------------------------------------------
# _build_csp_policy
# ---------------------------------------------------------------------------


def test_csp_policy_no_oidc_authority(mocker):
    from reporting.app import _build_csp_policy

    mocker.patch("reporting.settings.OIDC_AUTHORITY", "")
    policy = _build_csp_policy()
    assert "'self'" in policy
    assert "connect-src" in policy


def test_csp_policy_with_oidc_authority(mocker):
    from reporting.app import _build_csp_policy

    mocker.patch(
        "reporting.settings.OIDC_AUTHORITY",
        "https://idp.example.com/application/o/seizu",
    )
    policy = _build_csp_policy()
    assert "connect-src 'self' https://idp.example.com" in policy
    assert "frame-src https://idp.example.com" in policy


def test_csp_policy_oidc_origin_not_duplicated(mocker):
    """oidc origin appears exactly once in connect-src and once in frame-src."""
    from reporting.app import _build_csp_policy

    mocker.patch("reporting.settings.OIDC_AUTHORITY", "https://idp.example.com/o/app")
    policy = _build_csp_policy()
    assert "connect-src 'self' https://idp.example.com" in policy
    assert "frame-src https://idp.example.com" in policy
    # Appears once per directive (connect-src + frame-src), not duplicated within either.
    assert policy.count("https://idp.example.com") == 2


def test_csp_policy_includes_xss_hardening_directives(mocker):
    """script-src, base-uri, form-action, and frame-ancestors are all set."""
    from reporting.app import _build_csp_policy

    mocker.patch("reporting.settings.OIDC_AUTHORITY", "")
    policy = _build_csp_policy()
    assert "script-src 'self'" in policy
    assert "base-uri 'self'" in policy
    assert "form-action 'self'" in policy
    assert "frame-ancestors 'none'" in policy


def test_csp_policy_allows_inline_style_attributes(mocker):
    """style-src-attr 'unsafe-inline' is required for MUI / dynamic positioning libs."""
    from reporting.app import _build_csp_policy

    mocker.patch("reporting.settings.OIDC_AUTHORITY", "")
    policy = _build_csp_policy()
    assert "style-src-attr 'unsafe-inline'" in policy


def test_csp_policy_allows_data_image_uris(mocker):
    """img-src 'self' data: covers MUI/grid-layout inline SVG assets."""
    from reporting.app import _build_csp_policy

    mocker.patch("reporting.settings.OIDC_AUTHORITY", "")
    policy = _build_csp_policy()
    assert "img-src 'self' data:" in policy


def test_csp_policy_includes_nonce_in_style_src(mocker):
    from reporting.app import _build_csp_policy

    mocker.patch("reporting.settings.OIDC_AUTHORITY", "")
    policy = _build_csp_policy("abc123")
    assert "style-src 'self' 'nonce-abc123'" in policy


async def test_config_features_graph_sync_follows_its_setting(mocker):
    app = _make_app()
    mocker.patch("reporting.settings.GRAPH_SYNC_ENABLED", False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/config")).json()["features"]["graph_sync"] is False
    mocker.patch("reporting.settings.GRAPH_SYNC_ENABLED", True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/config")).json()["features"]["graph_sync"] is True


async def test_config_features_plugin_mcp_declarations_follows_the_match_mode(mocker):
    modes = ExternalPluginURLMatchMode
    async with AsyncClient(transport=ASGITransport(app=_make_app()), base_url="http://test") as client:
        for mode, required in ((modes.NONE, False), (modes.LAX, True), (modes.STRICT, True)):
            mocker.patch("reporting.settings.MCP_EXTERNAL_PLUGIN_URL_MATCH_MODE", mode)
            features = (await client.get("/api/v1/config")).json()["features"]
            assert features["plugin_mcp_declarations"] is required
