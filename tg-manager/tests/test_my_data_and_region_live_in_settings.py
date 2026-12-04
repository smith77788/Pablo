"""«Настройки»: свои данные, валюта и часовой пояс — там, где их ищут.

Живой обход мини-аппа (03.11.2026):

* выгрузка и удаление своих данных были только командами бота (/my_data,
  /delete_my_data) — в «Настройках» мини-аппа их не было;
* валюта отчётов пряталась в «Когортах и LTV»;
* часовой пояс «Тихих часов» молча брался у устройства — открыл мини-апп на
  компьютере в другом поясе, и тишина сдвинулась;
* «🔐 Секрет вебхука → Изменить» у владельца был мёртвой кнопкой: тост
  «настраивается в Railway».

Удаление необратимо: сервер требует то же слово, что и бот.
"""
from __future__ import annotations

import asyncio
import io
import zipfile

from tests.miniapp_source import js_function, miniapp_source


def _call(monkeypatch, method, path, body=None):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, owner_data

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 777)
    deleted: list[int] = []

    async def _export(pool, uid):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("README.txt", "ok")
        return buf.getvalue(), {"README": 1}

    async def _delete(pool, uid):
        deleted.append(uid)
        return {"deleted": {"tg_accounts": 3, "managed_bots": 2}}

    monkeypatch.setattr(owner_data, "export_owner_data", _export)
    monkeypatch.setattr(owner_data, "delete_owner_data", _delete)

    class _Pool:
        async def fetch(self, *a, **k): return []
        async def fetchrow(self, *a, **k): return None
        async def fetchval(self, *a, **k): return 0
        async def execute(self, *a, **k): return "OK"

    async def _go():
        app = web.Application()
        mini_app_api.setup_routes(app, _Pool())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            r = await (client.post(path, json=body) if method == "POST" else client.get(path))
            return r.status, await r.read(), dict(r.headers)
        finally:
            await client.close()

    status, raw, ctype = asyncio.run(_go())
    return status, raw, ctype, deleted


def test_delete_without_the_word_deletes_nothing(monkeypatch):
    status, _, _, deleted = _call(monkeypatch, "POST", "/api/miniapp/my_data/delete", {"confirm": "да"})
    assert status == 400 and deleted == []


def test_delete_with_the_word_deletes(monkeypatch):
    status, raw, _, deleted = _call(monkeypatch, "POST", "/api/miniapp/my_data/delete",
                                    {"confirm": "ПОДТВЕРЖДАЮ"})
    assert status == 200 and deleted == [777] and b'"deleted_rows": 5' in raw.replace(b'":5', b'": 5')


def test_export_is_a_zip(monkeypatch):
    status, raw, headers, _ = _call(monkeypatch, "GET", "/api/miniapp/my_data/export")
    assert status == 200 and "zip" in headers["Content-Type"]
    assert headers["Access-Control-Allow-Origin"] == "https://web.telegram.org"
    assert headers["Cache-Control"] == "private, no-store"
    assert headers["Content-Disposition"].startswith("attachment;")
    assert zipfile.ZipFile(io.BytesIO(raw)).namelist() == ["README.txt"]


def test_settings_screen_has_data_region_and_no_dead_button():
    src = miniapp_source()
    for marker in ('id="set-currency"', 'id="set-tz"', 'onclick="exportMyData()"',
                   'onclick="deleteMyData()"'):
        assert marker in src, marker
    assert "openWebhookSecretModal" not in src, "мёртвая кнопка секрета вебхука вернулась"
    save = js_function("saveSettings")
    assert "getElementById('set-tz')" in save, "пояс снова молча берётся у устройства"
    assert "money_settings" in save
    assert "ПОДТВЕРЖДАЮ" in js_function("deleteMyData")


def test_native_ticket_and_browser_session_keep_their_own_archive(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_my_data, owner_data
    from services.mini_app_auth import make_token, make_url_ticket

    key = "1:synthetic-archive-signing"
    path = "/api/miniapp/my_data/export"
    exported = []
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)

    async def build_archive(_pool, uid):
        exported.append(uid)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("owner.txt", str(uid))
        return buf.getvalue(), {}

    monkeypatch.setattr(owner_data, "export_owner_data", build_archive)

    async def run():
        app = web.Application()
        mini_app_my_data.setup_routes(app, None)
        async with TestClient(TestServer(app)) as client:
            before = await client.get(path, headers={"Origin": "https://web.telegram.org"})
            assert before.status == 401 and not exported
            tickets = [
                {"params": {"ticket": make_url_ticket(177, key, path, sid="synthetic-owner-177")}},
                {"headers": {"Authorization": "Bearer " + make_token(288, key)}},
            ]
            for uid, request in zip((177, 288), tickets, strict=True):
                response = await client.get(path, **request)
                assert response.status == 200
                assert response.headers["Cache-Control"] == "private, no-store"
                with zipfile.ZipFile(io.BytesIO(await response.read())) as saved:
                    assert saved.read("owner.txt") == str(uid).encode()
            assert exported == [177, 288]

    asyncio.run(run())
