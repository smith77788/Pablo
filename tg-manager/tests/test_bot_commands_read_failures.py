"""The commands editor replaces the whole list: unknown is never empty."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import bot_api, mini_app_api, mini_app_bots


class _Pool:
    def __init__(self, owner=True):
        self.owner = owner

    async def fetchrow(self, sql, bot_id, uid):
        assert "added_by=$2" in sql and "deleted_at IS NULL AND is_active" in sql
        assert (bot_id, uid) == (22, 777)
        return {"token": "mock-token"} if self.owner else None


def _read(monkeypatch, upstream, owner=True, authenticated=True):
    call = AsyncMock(return_value=upstream)
    monkeypatch.setattr(bot_api, "_call", call)
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _: 777 if authenticated else None)

    async def request():
        app = web.Application()
        mini_app_bots.setup_routes(app, _Pool(owner))
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/miniapp/bot/22/commands")
            return response.status, await response.json()

    return asyncio.run(request()), call


@pytest.mark.parametrize("upstream", [
    {"ok": False, "error_code": 401, "description": "sensitive token-shaped value"},
    {"ok": False, "error_code": 429, "parameters": {"retry_after": 200}},
    {"ok": True},
    {"ok": True, "result": {}},
    {"ok": True, "result": [{"command": "start"}]},
])
def test_editor_does_not_turn_failed_read_into_empty_menu(monkeypatch, upstream):
    (status, body), call = _read(monkeypatch, upstream)
    # 503, а не 502: отказ временный («повторите попытку»), и ровно так его
    # теперь отдаёт ручка вместе со строкой в логе. Важно здесь не число само
    # по себе, а что это НЕ успех с пустым списком — иначе редактор команд
    # заменил бы живое меню бота пустым.
    assert status == 503
    assert "commands" not in body
    assert "sensitive token-shaped value" not in str(body)
    call.assert_awaited_once()
    assert call.await_args.args[2] == "getMyCommands"


@pytest.mark.parametrize("commands", [[], [{"command": "start", "description": "Welcome"}]])
def test_authoritative_success_can_be_empty_or_nonempty(monkeypatch, commands):
    (status, body), call = _read(monkeypatch, {"ok": True, "result": commands})
    assert status == 200
    assert body == {"commands": commands}
    call.assert_awaited_once()


@pytest.mark.parametrize(("owner", "authenticated", "status"), [(False, True, 404), (True, False, 401)])
def test_no_upstream_request_when_read_is_not_authorized(monkeypatch, owner, authenticated, status):
    (actual, _), call = _read(monkeypatch, {"ok": True, "result": []}, owner, authenticated)
    assert actual == status
    call.assert_not_awaited()


def test_legacy_caller_keeps_empty_fallback(monkeypatch):
    call = AsyncMock(return_value={"ok": False})
    monkeypatch.setattr(bot_api, "_call", call)
    assert asyncio.run(bot_api.get_my_commands(None, "mock-token", "uk")) == []
    assert call.await_args.kwargs["language_code"] == "uk"
