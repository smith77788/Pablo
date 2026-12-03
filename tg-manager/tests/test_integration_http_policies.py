"""Настоящие HTTP-заголовки приложения разрешают новые явные действия."""
from pathlib import Path

import config
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_ton_wallet as wallet
from services.security import security_middleware


@pytest.mark.asyncio
async def test_miniapp_permissions_and_exact_wallet_origins():
    app = web.Application(middlewares=[security_middleware()])

    async def html(request):
        return web.Response(text="<html><body>Infragram</body></html>", content_type="text/html")

    for path in ("/miniapp", "/miniapp/", "/miniapp/index.html", "/other"):
        app.router.add_get(path, html)
    async with TestClient(TestServer(app)) as client:
        for path in ("/miniapp", "/miniapp/", "/miniapp/index.html"):
            response = await client.get(path)
            policy = response.headers["Permissions-Policy"]
            assert "microphone=(self)" in policy and "camera=()" in policy
            csp = dict((p.strip().split(" ", 1)) for p in response.headers["Content-Security-Policy"].split(";") if p.strip())
            assert set(csp["connect-src"].split()) == {
                "'self'", "https://bridge.tonapi.io", "https://connect.tonhubapi.com",
                "https://walletbot.me", "https://tonconnectbridge.mytonwallet.org",
            }
            assert csp["default-src"] == "'self'"
            assert csp["font-src"] == "'self' data:"
            assert csp["img-src"] == "'self' data: blob:"
            assert "data:" not in csp["script-src"] and "https:" not in csp["script-src"]
        response = await client.get("/other")
        assert "microphone=()" in response.headers["Permissions-Policy"]
        assert "connect-src 'self';" in response.headers["Content-Security-Policy"]
        assert "bridge.tonapi.io" not in response.headers["Content-Security-Policy"]


@pytest.mark.asyncio
async def test_ton_manifest_is_public_configured_and_icon_is_png(monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "")
    monkeypatch.setattr(config, "MINI_APP_URL", "https://infragram.example/miniapp/")
    app = web.Application(middlewares=[security_middleware()])
    wallet.setup_routes(app, None)
    icon = Path(__file__).resolve().parents[1] / "mini_app/tonconnect-icon.png"

    async def image(request):
        return web.FileResponse(icon)

    app.router.add_get("/miniapp/tonconnect-icon.png", image)
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/tonconnect-manifest.json", headers={"Host": "attacker.example"})
        assert response.status == 200
        assert await response.json() == {
            "url": "https://infragram.example/miniapp/", "name": "Infragram",
            "iconUrl": "https://infragram.example/miniapp/tonconnect-icon.png",
        }
        assert response.headers["Access-Control-Allow-Origin"] == "*"
        response = await client.get("/miniapp/tonconnect-icon.png")
        assert response.status == 200 and (await response.read()).startswith(b"\x89PNG\r\n\x1a\n")
        response = await client.get("/api/miniapp/ton-wallet/portfolio?address=0:" + "1" * 64)
        assert response.status == 401
        monkeypatch.setattr(config, "PUBLIC_BASE_URL", "https://user:password@attacker.example")
        assert (await client.get("/tonconnect-manifest.json")).status == 503
