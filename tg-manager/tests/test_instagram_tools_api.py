"""Настоящий HTTP POST → авторизация → редактор; без БД и сети Instagram."""
import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api as api
from services import mini_app_instagram_tools as routes


@pytest.fixture
def auth_module(monkeypatch):
    monkeypatch.setattr(api, '_get_uid', lambda request: 123)
    return api


async def _post(payload, **kwargs):
    app = web.Application()
    routes.setup_routes(app, None)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/miniapp/instagram/tools", **{**payload, **kwargs})
        return response.status, await response.json()


def test_http_authentication_blocks_before_body_or_service(auth_module, monkeypatch):
    calls = []
    monkeypatch.setattr(auth_module, "_get_uid", lambda request: calls.append(request.path) or None)
    monkeypatch.setattr(routes, "run_tool", lambda data: pytest.fail("Нет авторизации"))
    status, body = asyncio.run(_post({"data": "not-json"}))
    assert status == 401 and "Войдите" in body["error"]
    assert calls == ["/api/miniapp/instagram/tools"]


@pytest.mark.parametrize("payload, expected", [
    ({"action": "caption", "text": "Текст #контент"}, "hashtags"),
    ({"action": "reel", "text": "Снять ролик"}, "beats"),
    ({"action": "metrics", "rows": [{"views": 20, "median": 10}]}, "ranked"),
    ({"action": "profiles", "username": "brand"}, "profiles"),
    ({"action": "reply", "text": "Стоимость?"}, "suggested_reply"),
])
def test_authenticated_http_executes_real_tool(auth_module, payload, expected):
    status, body = asyncio.run(_post({"json": payload}))
    assert status == 200
    assert body["action"] == payload["action"]
    assert expected in body["result"]


@pytest.mark.parametrize("raw", ["{", "[]", '{"action":"reel","text":"x","wpm":NaN}',
                                  '{"action":"metrics","rows":[{"views":1e999}]}'])
def test_invalid_json_or_numbers_returns_400(auth_module, raw):
    status, body = asyncio.run(_post({"data": raw}))
    assert status == 400 and body["error"]


def test_oversized_request_rejected(auth_module):
    status, _ = asyncio.run(_post({"data": b"x" * (routes.MAX_BODY + 1)}))
    assert status == 413


def test_chunked_oversized_request_rejected(auth_module):
    async def chunks():
        for _ in range(18):
            yield b"x" * 8192
    status, _ = asyncio.run(_post({"data": chunks()}))
    assert status == 413
