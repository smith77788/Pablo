"""Маршрут управления не доверяет owner из тела и сообщает реальные отказы."""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api, mini_app_instagram_campaigns
from services.instagram import InstagramError


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42 if request.headers.get("Authorization") else None)
    app = web.Application()
    mini_app_instagram_campaigns.setup_routes(app, object())
    async with TestClient(TestServer(app)) as http:
        yield http


@pytest.mark.asyncio
async def test_control_requires_login_before_body_or_storage(client, monkeypatch):
    call = AsyncMock()
    monkeypatch.setattr(mini_app_instagram_campaigns, "control_campaign", call)
    response = await client.post("/api/miniapp/instagram/campaigns/control", data="invalid")
    assert response.status == 401
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_control_scopes_owner_and_forwards_expected_snapshot(client, monkeypatch):
    call = AsyncMock(return_value={"ok": True, "campaign": {"id": 7, "status": "paused"}})
    monkeypatch.setattr(mini_app_instagram_campaigns, "control_campaign", call)
    response = await client.post("/api/miniapp/instagram/campaigns/control", headers={"Authorization": "test"},
                                 json={"op_id": 7, "owner_id": 999, "action": "pause",
                                       "expected_status": "pending", "expected_pause_requested": False})
    assert response.status == 200
    assert call.call_args.args[1:] == (42, 7, "pause", "pending", False)


@pytest.mark.asyncio
async def test_stale_control_is_an_error_not_false_success(client, monkeypatch):
    call = AsyncMock(side_effect=InstagramError("Состояние рассылки изменилось. Обновите экран", 409))
    monkeypatch.setattr(mini_app_instagram_campaigns, "control_campaign", call)
    response = await client.post("/api/miniapp/instagram/campaigns/control", headers={"Authorization": "test"},
                                 json={"op_id": 7, "action": "cancel", "expected_status": "pending"})
    assert response.status == 409
    assert "изменилось" in (await response.json())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [True, None, -1, "1.5", 2**63])
async def test_invalid_operation_id_cannot_reach_control(client, monkeypatch, value):
    call = AsyncMock()
    monkeypatch.setattr(mini_app_instagram_campaigns, "control_campaign", call)
    response = await client.post("/api/miniapp/instagram/campaigns/control", headers={"Authorization": "test"},
                                 json={"op_id": value, "action": "pause", "expected_status": "pending"})
    assert response.status == 400
    call.assert_not_awaited()
