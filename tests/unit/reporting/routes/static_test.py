import re

from httpx import ASGITransport, AsyncClient

from tests.unit.cached_app import cached_app


async def test_healthcheck(mocker):
    app = cached_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/healthcheck")
    assert ret.status_code == 200
    assert ret.json() == {"success": True}


async def test_security_headers_present():
    app = cached_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ret = await client.get("/healthcheck")
    headers = {k.lower(): v for k, v in ret.headers.items()}
    assert headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert headers["x-content-type-options"] == "nosniff"
    csp = headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "form-action 'self'" in csp
    assert "script-src 'self'" in csp


async def test_index(mocker, tmp_path):
    # Create a minimal build fixture so the test doesn't rely on a built frontend.
    (tmp_path / "index.html").write_text(
        "<!DOCTYPE html><html><head>"
        '<meta property="csp-nonce" content="{{ csp_nonce() }}" />'
        '</head><body><div id="root"></div></body></html>'
    )
    (tmp_path / "favicon.png").write_bytes(b"")
    static_dir = tmp_path / "static"
    static_dir.mkdir(parents=True)
    (static_dir / "app.js").write_text("// app")

    mocker.patch("reporting.settings.STATIC_FOLDER", str(tmp_path))

    app = cached_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # SPA fallback serves index.html for unknown paths
        ret = await client.get("/")
        assert ret.status_code == 200
        csp = ret.headers["content-security-policy"]
        nonce_match = re.search(r"style-src 'self' 'nonce-([^']+)'", csp)
        assert nonce_match is not None
        nonce = nonce_match.group(1)
        assert f'<meta property="csp-nonce" content="{nonce}" />' in ret.text

        # Known root-level static file
        ret = await client.get("/favicon.png")
        assert ret.status_code == 200

        # Static JS file
        ret = await client.get("/static/app.js")
        assert ret.status_code == 200
