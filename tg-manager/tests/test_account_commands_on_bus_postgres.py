"""Заметка и метаданные аккаунта идут через командную шину — и отвечают как раньше.

Первый вертикальный срез `core.commands`: ручки мини-аппа
`/account/{id}/note` и `/account/{id}/meta` стали транспортом, а проверка
владельца, разбор полей и запись — командами `core/domain/accounts`.
Проверяется на живой базе и через подписанную ручку:

* прежние ответы и коды (200 / 400 / 404) — обратная совместимость экрана;
* чужой аккаунт не меняется и отвечает «не найден», как несуществующий;
* повтор с тем же номером запроса не пишет второй раз, а с другим
  содержимым под тем же номером — конфликт 409.
"""
from __future__ import annotations

import os
import uuid
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_accounts, mini_app_api
from services.mini_app_auth import make_token

OWNER, OTHER = 9744101, 9744102
ACC, FOREIGN = 2744101, 2744102
KEY = "synthetic-account-commands-signing-key"
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")


def _app(monkeypatch, pool):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: KEY)
    app = web.Application()
    mini_app_accounts.setup_routes(app, pool)
    return app


async def _post(client, path, body, actor=OWNER):
    headers = {"Authorization": f"Bearer {make_token(actor, KEY)}"}
    async with client.post(path, json=body, headers=headers) as r:
        return r.status, await r.json()


async def test_note_and_meta_keep_their_contract_through_the_bus(monkeypatch):
    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1", None}
    async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
        await pool.execute("DELETE FROM tg_accounts WHERE id = ANY($1::bigint[])", [ACC, FOREIGN])
        await pool.execute("DELETE FROM action_receipts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
        await pool.execute(
            "INSERT INTO tg_accounts(id, owner_id, phone, session_str, first_name) VALUES "
            "($1,$3,'fx-cmd-1','synthetic','Старое'),($2,$4,'fx-cmd-2','synthetic','Чужое')",
            ACC, FOREIGN, OWNER, OTHER)
        try:
            async with TestClient(TestServer(_app(monkeypatch, pool))) as c:
                # Заметка: прежний ответ {"ok": True}.
                st, js = await _post(c, f"/api/miniapp/account/{ACC}/note", {"note": "  важный  "})
                assert (st, js) == (200, {"ok": True})
                assert await pool.fetchval("SELECT account_notes FROM tg_accounts WHERE id=$1", ACC) == "важный"

                # Чужой аккаунт — «не найден», и строка не тронута.
                st, js = await _post(c, f"/api/miniapp/account/{FOREIGN}/note", {"note": "x"})
                assert st == 404 and js.get("error") == "Аккаунт не найден"
                st, _ = await _post(c, f"/api/miniapp/account/{FOREIGN}/meta", {"label": "x"})
                assert st == 404
                assert await pool.fetchval("SELECT first_name FROM tg_accounts WHERE id=$1", FOREIGN) == "Чужое"
                assert await pool.fetchval("SELECT account_notes FROM tg_accounts WHERE id=$1", FOREIGN) is None

                # Метаданные: проверки ввода с прежними текстами и кодом 400.
                for body, err in (({}, "Нечего обновлять"), ({"label": "  "}, "Метка не может быть пустой"),
                                  ({"stage": "космос"}, "Неизвестный статус")):
                    st, js = await _post(c, f"/api/miniapp/account/{ACC}/meta", body)
                    assert st == 400 and js.get("error") == err, (body, st, js)

                st, js = await _post(c, f"/api/miniapp/account/{ACC}/meta",
                                     {"label": "Новое", "stage": "READY", "cluster": "  eu "})
                assert (st, js) == (200, {"ok": True})
                row = await pool.fetchrow("SELECT first_name, stage, cluster FROM tg_accounts WHERE id=$1", ACC)
                assert tuple(row) == ("Новое", "ready", "eu")

                # Номер запроса: повтор не пишет второй раз, другое содержимое — 409.
                rid = str(uuid.uuid4())
                st, js = await _post(c, f"/api/miniapp/account/{ACC}/meta", {"label": "Раз", "request_id": rid})
                assert (st, js) == (200, {"ok": True})
                await pool.execute("UPDATE tg_accounts SET first_name='Тронуто' WHERE id=$1", ACC)
                st, js = await _post(c, f"/api/miniapp/account/{ACC}/meta", {"label": "Раз", "request_id": rid})
                assert (st, js) == (200, {"ok": True, "replayed": True})
                assert await pool.fetchval("SELECT first_name FROM tg_accounts WHERE id=$1", ACC) == "Тронуто"
                st, js = await _post(c, f"/api/miniapp/account/{ACC}/meta", {"label": "Два", "request_id": rid})
                assert st == 409
                assert await pool.fetchval(
                    "SELECT count(*) FROM action_receipts WHERE owner_id=$1 AND action='account.set_meta'",
                    OWNER) == 1
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id = ANY($1::bigint[])", [ACC, FOREIGN])
            await pool.execute("DELETE FROM action_receipts WHERE owner_id = ANY($1::bigint[])", [OWNER, OTHER])
