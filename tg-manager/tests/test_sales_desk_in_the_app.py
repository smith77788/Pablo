"""Пульт продаж в мини-аппе: «Взять диалог», «Вернуть боту» и ответ клиенту.

В боте у уведомления о передаче клиента человеку были кнопки «🙋 Взять диалог»
и «↩️ Вернуть боту», ответ уходил «ответом на сообщение». В мини-аппе тревога
«Ждут живого человека» вела во Входящие, где ответить клиенту бота-продавца
было нельзя («только в Telegram»), а вернуть диалог боту — нечем. Теперь та же
тревога открывает пульт (services/mini_app_sales_desk.py, mini_app/sales_desk.js),
который зовёт те же функции services/sales_desk, что и бот.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from aiohttp import web

from services import mini_app_api as M
from services import mini_app_sales_desk as D
from services import sales_desk as sd

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "mini_app"
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
UID, MEMBER, STRANGER = 771201, 771202, 771203
BOT = 771209001


class _Req:
    def __init__(self, body=None, bot_id=str(BOT), chat_id="55"):
        self._body = body
        self.headers = {}
        self.query = {}
        self.match_info = {"bot_id": bot_id, "chat_id": chat_id}

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


def _call(monkeypatch, method, path, body=None, pool=None, uid=UID, **ids):
    monkeypatch.setattr(M, "_get_uid", lambda r: uid)
    app = web.Application()
    D.setup_routes(app, pool or object())
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == method and (info.get("formatter") or info.get("path")) == path:
            return asyncio.run(r.handler(_Req(body, **ids)))
    raise AssertionError(path)


def _json(resp):
    return json.loads(resp.body.decode("utf-8"))


TAKE = "/api/miniapp/sales/desk/{bot_id}/{chat_id}/take"
BACK = "/api/miniapp/sales/desk/{bot_id}/{chat_id}/return"
REPLY = "/api/miniapp/sales/desk/{bot_id}/{chat_id}/reply"


def test_row_view_names_client_and_bot_and_last_question():
    r = {"bot_id": BOT, "customer_chat_id": 55, "assigned_user_id": UID,
         "history": json.dumps([{"role": "user", "content": "Есть размер M?"},
                                {"role": "assistant", "content": "Позову человека"}]),
         "bot_username": "shop_bot", "username": None, "first_name": "Аня", "last_name": "К",
         "handed_off_at": datetime(2026, 12, 24, tzinfo=timezone.utc), "last_at": None}
    v = D.row_view(r, UID)
    assert v["client"] == "Аня К" and v["bot"] == "@shop_bot" and v["last"] == "Есть размер M?"
    assert v["mine"] and v["taken"] and v["handed_off_at"].startswith("2026-12-24")
    assert not D.row_view(r, MEMBER)["mine"]


def test_clean_text_refuses_empty_and_too_long():
    assert D.clean_text("  да  ") == ("да", None)
    assert D.clean_text("")[1] and D.clean_text(None)[1]
    assert D.clean_text("я" * (D.TEXT_MAX + 1))[1]


def test_routes_need_a_session_and_a_real_dialog(monkeypatch):
    for path in (TAKE, BACK, REPLY):
        assert _call(monkeypatch, "POST", path, {"text": "x"}, uid=None).status == 401
        assert _call(monkeypatch, "POST", path, {"text": "x"}, bot_id="abc").status == 400
        # bot_id < 0 — клиент менеджера на аккаунте флота, он тоже здесь; ноль — не диалог.
        assert _call(monkeypatch, "POST", path, {"text": "x"}, bot_id="0").status == 400
    assert _call(monkeypatch, "GET", "/api/miniapp/sales/desk", uid=None).status == 401


def test_take_and_return_use_the_bot_buttons_functions(monkeypatch):
    seen = []

    async def take(pool, actor, bot_id, chat_id):
        seen.append(("take", actor, bot_id, chat_id))
        return actor == UID

    async def back(pool, actor, bot_id, chat_id):
        seen.append(("return", actor, bot_id, chat_id))
        return False
    monkeypatch.setattr(sd, "take_dialog", take)
    monkeypatch.setattr(sd, "return_to_bot", back)
    assert _call(monkeypatch, "POST", TAKE).status == 200
    assert _call(monkeypatch, "POST", TAKE, uid=STRANGER).status == 404
    r = _call(monkeypatch, "POST", BACK)
    assert r.status == 200 and _json(r) == {"ok": True, "returned": False}
    assert seen == [("take", UID, BOT, 55), ("take", STRANGER, BOT, 55), ("return", UID, BOT, 55)]


def test_reply_goes_through_deliver_staff_text_as_the_bot_owner(monkeypatch):
    sent = []

    class Pool:
        async def fetchval(self, sql, actor, bot_id):
            return UID if actor in (UID, MEMBER) else None

    async def deliver(pool, http, bot, owner_id, bot_id, customer, text):
        sent.append((owner_id, bot_id, customer, text))
        return None if text != "сбой" else "Telegram не принял сообщение: клиент мог заблокировать бота."
    monkeypatch.setattr(sd, "deliver_staff_text", deliver)
    assert _call(monkeypatch, "POST", REPLY, {"text": ""}, pool=Pool()).status == 400
    assert _call(monkeypatch, "POST", REPLY, {"text": "Да, есть"}, pool=Pool(), uid=MEMBER).status == 200
    assert _call(monkeypatch, "POST", REPLY, {"text": "Да"}, pool=Pool(), uid=STRANGER).status == 404
    r = _call(monkeypatch, "POST", REPLY, {"text": "сбой"}, pool=Pool())
    assert r.status == 409 and "заблокировать" in _json(r)["error"]
    # Человек из команды отвечает от имени бота владельца.
    assert sent == [(UID, BOT, 55, "Да, есть"), (UID, BOT, 55, "сбой")]


def test_invoice_is_built_only_for_an_order_of_my_bots(monkeypatch):
    from services import crm_invoice
    asked = []

    async def for_actor(pool, actor, order_id):
        asked.append((actor, order_id))
        return {"id": order_id} if actor == UID else None
    monkeypatch.setattr(crm_invoice, "for_actor", for_actor)
    monkeypatch.setattr(crm_invoice, "build_docx", lambda order: b"DOCX")
    path = "/api/miniapp/sales/order/{oid}/invoice.docx"

    def call(uid, oid="17"):
        monkeypatch.setattr(M, "_get_uid", lambda r: uid)
        app = web.Application()
        D.setup_routes(app, object())
        for r in app.router.routes():
            info = r.resource.get_info() if r.resource else {}
            if r.method == "GET" and info.get("formatter") == path:
                req = _Req()
                req.match_info = {"oid": oid}
                return asyncio.run(r.handler(req))
        raise AssertionError(path)
    r = call(UID)
    assert r.status == 200 and r.body == b"DOCX"
    assert 'filename="invoice-17.docx"' in r.headers["Content-Disposition"]
    assert call(STRANGER).status == 404 and call(UID, "x").status == 400 and call(None).status == 401
    assert asked == [(UID, 17), (STRANGER, 17)]
    js = (APP / "screens/sales_manager.js").read_text(encoding="utf-8")
    assert "openTicketLink(\\'/api/miniapp/sales/order/' + Number(o.id) + '/invoice.docx\\')" in js


def test_shift_is_the_same_switch_as_in_team(monkeypatch):
    from services import sales_team as st
    state = {"on": True}

    async def set_shift(pool, user_id, on):
        if user_id != MEMBER:
            return 0
        state["on"] = on
        return 1

    async def teams_of(pool, user_id):
        return [{"owner_id": UID, "on_shift": state["on"]}] if user_id == MEMBER else []
    monkeypatch.setattr(st, "set_shift", set_shift)
    monkeypatch.setattr(st, "teams_of", teams_of)
    path = "/api/miniapp/sales/desk/shift"
    r = _call(monkeypatch, "POST", path, {"on": False}, uid=MEMBER)
    assert r.status == 200 and _json(r)["shift"] == {"teams": 1, "on": False}
    assert _call(monkeypatch, "POST", path, {"on": True}, uid=STRANGER).status == 404
    assert _call(monkeypatch, "POST", path, {"on": "да"}, uid=MEMBER).status == 400
    assert D.shift_view([]) == {"teams": 0, "on": False}
    js = (APP / "sales_desk.js").read_text(encoding="utf-8")
    assert "post('/api/miniapp/sales/desk/shift', {on: !sh.on})" in js
    team = (APP / "screens/sales_manager.js").read_text(encoding="utf-8")
    assert "onclick=\"spHome(\\'go:desk\\')\">🙋 Пульт: смена и диалоги</button>" in team
    assert "командой /team в боте" not in team


def test_the_handoffs_alert_opens_the_desk():
    from services import sales_home
    a = sales_home.alerts({"handoffs": 2}, ai_down=False, personas=[{"is_active": True}])
    assert {"key": "handoffs", "text": "Ждут живого человека: 2", "go": "desk"} in a
    js = (APP / "screens/sales_manager.js").read_text(encoding="utf-8")
    assert "if (to === 'desk') return import(new URL('sales_desk.js', document.baseURI)).then(m => m.openSalesDesk()" in js


def test_the_module_reaches_every_route():
    js = (APP / "sales_desk.js").read_text(encoding="utf-8")
    assert "export async function openSalesDesk()" in js
    assert "api('/api/miniapp/sales/desk')" in js and "'/api/miniapp/sales/desk/' + encodeURIComponent" in js
    for tail in ("'/reply'", "'/take'", "'/return'"):
        assert "dialogPath(at(b)) + " + tail in js, tail
    assert "esc(d.client)" in js and "esc(d.last)" in js


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_the_list_shows_only_handed_off_dialogs_of_my_bots_and_my_team():
    async def go():
        import asyncpg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        bots = [BOT, BOT + 1]
        try:
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.execute("DELETE FROM sales_team WHERE owner_id = $1", UID)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.execute(
                "INSERT INTO managed_bots (bot_id, added_by, token, username, first_name) "
                "VALUES ($1, $2, 'x', 'shop_bot', 'Shop'), ($3, $4, 'y', 'alien_bot', 'Alien')",
                BOT, UID, BOT + 1, STRANGER)
            await pool.execute(
                "INSERT INTO sales_team (owner_id, user_id, role) VALUES ($1, $2, 'manager')", UID, MEMBER)
            await pool.execute(
                "INSERT INTO bot_sales_dialogs (bot_id, customer_chat_id, owner_id, handed_off, history) "
                "VALUES ($1, 55, $2, TRUE, '[{\"role\":\"user\",\"content\":\"Позовите человека\"}]'::jsonb), "
                "       ($1, 56, $2, FALSE, '[]'::jsonb), ($3, 57, $4, TRUE, '[]'::jsonb)",
                BOT, UID, BOT + 1, STRANGER)
            for who in (UID, MEMBER):
                rows = [D.row_view(dict(r), who) for r in await pool.fetch(D._LIST_SQL, who, D.LIMIT)]
                assert [(r["bot_id"], r["chat_id"]) for r in rows] == [(BOT, 55)], who
                assert rows[0]["last"] == "Позовите человека"
            assert await pool.fetch(D._LIST_SQL, 771299, D.LIMIT) == []
            # «Взять» и «Вернуть» — те же функции, что у кнопок бота, на этой же строке.
            assert await sd.take_dialog(pool, MEMBER, BOT, 55)
            row = await pool.fetchrow(D._LIST_SQL, UID, D.LIMIT)
            assert D.row_view(dict(row), MEMBER)["mine"]
            assert await sd.return_to_bot(pool, UID, BOT, 55)
            assert await pool.fetch(D._LIST_SQL, UID, D.LIMIT) == []
        finally:
            await pool.execute("DELETE FROM bot_sales_dialogs WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.execute("DELETE FROM sales_team WHERE owner_id = $1", UID)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.close()
    asyncio.run(go())
