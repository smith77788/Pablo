"""Authenticated Farm CSV responses must not be reused across sessions."""
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_farm
from services.mini_app_auth import make_token


@pytest.mark.asyncio
async def test_export_scopes_signed_owner_and_sends_no_store(monkeypatch):
    key = "only-synthetic-fixture"
    calls = []

    async def export(_pool, uid, **filters):
        calls.append((uid, filters["q"]))
        return f"synthetic private fixture {uid}"

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    monkeypatch.setattr(mini_app_farm.rf, "export_csv", export)
    app = web.Application()
    mini_app_farm.setup_routes(app, object())
    async with TestClient(TestServer(app)) as client:
        path = "/api/miniapp/farm/export?q=synthetic"
        assert (await client.get(path)).status == 401
        assert not calls
        for uid in (401701, 401702):
            response = await client.get(
                path, headers={"Authorization": "Bearer " + make_token(uid, key)})
            assert response.status == 200
            assert response.headers["Cache-Control"] == "private, no-store"
            assert await response.json() == {"ok": True, "csv": f"synthetic private fixture {uid}"}
        assert calls == [(401701, "synthetic"), (401702, "synthetic")]
