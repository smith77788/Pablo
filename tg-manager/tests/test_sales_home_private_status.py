"""Read-only sales status must follow the central local inference boundary."""
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import ai_gateway, ai_watch, mini_app_api, mini_app_sales_home, sales_home
from services.mini_app_auth import make_token


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [False, True])
async def test_home_reports_local_inference_unavailable(monkeypatch, configured):
    uid = 4250 + int(configured)
    secret = "100000:synthetic-sales-status"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    monkeypatch.setattr(ai_watch, "is_down", lambda: False)
    assert ai_gateway.local_model_available() is False
    class Pool:
        async def fetchrow(self, query, owner, *args):
            assert owner == uid
            return {}
        async def fetch(self, query, owner, *args):
            assert owner == uid
            if query == sales_home._PERSONAS_SQL and configured:
                return [{"id": 7, "name": "fixture", "is_active": True, "bot_id": 9}]
            return []
    app = web.Application()
    mini_app_sales_home.setup_routes(app, Pool())
    async with TestClient(TestServer(app)) as client:
        path = "/api/miniapp/sales/home"
        assert (await client.get(path)).status == 401
        response = await client.get(path, headers={"Authorization": "Bearer " +
            make_token(uid, secret, sid="sales-status-fixture")})
        assert response.status == 200
        data = await response.json()
        assert data["inference_available"] is False
        assert bool(data["personas"]) is configured
        if configured:
            assert data["personas"][0]["is_active"] is True


def test_saved_configuration_does_not_claim_runtime_available():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[1] / "mini_app/screens/sales_manager.js").read_text()
    assert "toast('Настройки менеджера сохранены')" in source
    assert "toast('Менеджер работает" not in source
