"""Присмотр за бизнес-ботом аккаунтов на настоящей базе (services/business_bot_watch).

Что держим:
  • бота сняли на аккаунте → «Отключён в Telegram» и ОДНА тревога владельцу;
    вернули до отправки — тревоги нет; сбой доставки — тревога ждёт повтора;
  • отключение кнопкой в Infragram тревогой не становится;
  • снимок прав из business_connection доходит до карточки;
  • сверка с Telegram находит снятое подключение, временный сбой ничего не ломает;
  • другой аккаунт того же владельца — «свой», чужой и сам аккаунт — нет;
  • «кого видит бот» и «Отключить» в мини-аппе — только своему аккаунту.
"""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace as N
from urllib.parse import urlsplit

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

OWNER = 880560
OTHER = 880561
UID = 7_770_560
KEY = "synthetic-business-bot-watch-key"


async def _pool():
    import asyncpg
    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    return await asyncpg.create_pool(DSN, min_size=1, max_size=4)


async def _clean(pool):
    await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])",
                       [OWNER, OTHER])
    await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                       [OWNER, OTHER])
    await pool.execute(
        "DELETE FROM business_bot_identities WHERE tg_user_id BETWEEN $1 AND $2",
        UID, UID + 100)


async def _acc(pool, owner, uid, phone):
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id, username, is_active) "
        "VALUES ($1, $2, 'x', $3, $4, TRUE) RETURNING id", owner, phone, uid, f"fleet{uid}")


async def _row(pool, acc_id):
    return await pool.fetchrow(
        "SELECT status, can_reply, alert, rights, scope, checked_at "
        "FROM account_business_bot WHERE account_id=$1", acc_id)


def _capture_notify(monkeypatch, result=True):
    from database import db
    sent: list = []

    async def _notify(pool, bot, user_id, pref, text, *a, **k):
        sent.append((user_id, pref, text, k.get("link")))
        return result
    monkeypatch.setattr(db, "notify_if_enabled", _notify)
    return sent


def test_removed_bot_alerts_the_owner_once(monkeypatch):
    from services import account_business_bot as bb
    from services import business_bot_watch as watch
    sent = _capture_notify(monkeypatch)

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            a = await _acc(pool, OWNER, UID + 1, "+79990560001")
            rights = {"can_reply": True, "can_read_messages": True, "can_transfer_stars": True}
            await bb.note_connection(pool, UID + 1, is_enabled=True, can_reply=True,
                                     connection_id="fixture-bbw-1", rights=rights)
            r = await _row(pool, a)
            assert r["status"] == bb.CONNECTED and r["alert"] is None
            assert json.loads(r["rights"]) == rights and r["checked_at"] is not None
            card = bb.describe(await bb.get_status(pool, OWNER, a))
            assert card["extra_rights"] == ["переводить звёзды"], card

            await bb.note_connection(pool, UID + 1, is_enabled=False, can_reply=False,
                                     connection_id="fixture-bbw-1")
            r = await _row(pool, a)
            assert (r["status"], r["alert"]) == (bb.DISABLED, "off")
            assert await watch.drain_alerts(pool, None) == 1
            assert await watch.drain_alerts(pool, None) == 0, "тревога ушла дважды"
            assert len(sent) == 1
            owner, pref, text, link = sent[0]
            assert owner == OWNER and pref == "restriction" and "@fleet" in text
            assert link == {"fn": "openAccount", "arg": a}
            assert (await _row(pool, a))["alert"] is None
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_lost_reply_right_restored_before_sending_stays_quiet(monkeypatch):
    from services import account_business_bot as bb
    from services import business_bot_watch as watch
    sent = _capture_notify(monkeypatch)

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            a = await _acc(pool, OWNER, UID + 2, "+79990560002")
            for reply in (True, False):
                await bb.note_connection(pool, UID + 2, is_enabled=True, can_reply=reply,
                                         connection_id="fixture-bbw-2")
            assert (await _row(pool, a))["alert"] == "no_reply"
            await bb.note_connection(pool, UID + 2, is_enabled=True, can_reply=True,
                                     connection_id="fixture-bbw-2")
            assert await watch.drain_alerts(pool, None) == 0
            assert sent == [] and (await _row(pool, a))["alert"] is None
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_failed_delivery_keeps_the_alert(monkeypatch):
    from services import account_business_bot as bb
    from services import business_bot_watch as watch
    _capture_notify(monkeypatch, result=False)

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            a = await _acc(pool, OWNER, UID + 3, "+79990560003")
            await bb.note_connection(pool, UID + 3, is_enabled=True, can_reply=True)
            await bb.note_connection(pool, UID + 3, is_enabled=False, can_reply=False)
            assert await watch.drain_alerts(pool, None) == 0
            assert (await _row(pool, a))["alert"] == "off", "тревога потерялась на сбое доставки"
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_own_disconnect_is_not_an_alert(monkeypatch):
    from services import account_business_bot as bb

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            a = await _acc(pool, OWNER, UID + 4, "+79990560004")
            await bb.note_connection(pool, UID + 4, is_enabled=True, can_reply=True)
            await bb.set_status(pool, a, bb.OFF, None, can_reply=False)
            await bb.note_connection(pool, UID + 4, is_enabled=False, can_reply=False)
            r = await _row(pool, a)
            assert (r["status"], r["alert"]) == (bb.OFF, None)
            summary = await bb.bulk_summary(pool, OWNER)
            assert a not in summary["ids"], "«Подключить ко всем» перебил бы ручное отключение"
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_reconcile_finds_what_telegram_dropped(monkeypatch):
    from services import account_business_bot as bb
    from services import business_bot_watch as watch
    monkeypatch.setattr(watch, "_RECONCILE_GAP_S", 0)
    monkeypatch.setattr(watch, "_RECONCILE_BATCH", 100000)
    asked: list = []

    class _Bot:
        async def get_business_connection(self, business_connection_id):
            asked.append(business_connection_id)
            if business_connection_id == "fixture-bbw-off":
                return N(is_enabled=False, rights=N(can_reply=False))
            if business_connection_id == "fixture-bbw-gone":
                raise RuntimeError("Bad Request: BUSINESS_CONNECTION_INVALID")
            if business_connection_id == "fixture-bbw-flaky":
                raise RuntimeError("timeout")
            return N(is_enabled=True, rights=N(can_reply=True, can_read_messages=True))

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            ids = {}
            for i, conn in enumerate(("off", "gone", "flaky", "fresh", "ok"), start=10):
                acc = await _acc(pool, OWNER, UID + i, f"+799905600{i}")
                await bb.set_status(pool, acc, bb.CONNECTED, "", can_reply=True,
                                    connection_id=f"fixture-bbw-{conn}")
                ids[conn] = acc
            await pool.execute(
                "UPDATE account_business_bot SET checked_at=now() WHERE account_id=$1",
                ids["fresh"])
            await watch.reconcile_once(pool, _Bot())
            assert "fixture-bbw-fresh" not in asked, "свежую сверку повторили"
            st = {k: await _row(pool, v) for k, v in ids.items()}
            assert (st["off"]["status"], st["off"]["alert"]) == (bb.DISABLED, "off")
            assert st["gone"]["status"] == bb.DISABLED
            assert st["flaky"]["status"] == bb.CONNECTED and st["flaky"]["checked_at"]
            assert st["ok"]["status"] == bb.CONNECTED and st["ok"]["alert"] is None
            assert json.loads(st["ok"]["rights"]) == {"can_reply": True,
                                                      "can_read_messages": True}
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_fleet_peer_is_the_same_owners_other_account():
    from services import account_business_bot as bb
    from services import business_bot_watch as watch

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            a = await _acc(pool, OWNER, UID + 20, "+79990560020")
            await _acc(pool, OWNER, UID + 21, "+79990560021")
            await _acc(pool, OTHER, UID + 22, "+79990560022")
            await bb.set_status(pool, a, bb.CONNECTED, "", can_reply=True,
                                connection_id="fixture-bbw-peer")
            assert await watch.is_fleet_peer(pool, "fixture-bbw-peer", UID + 21)
            assert not await watch.is_fleet_peer(pool, "fixture-bbw-peer", UID + 22)
            assert not await watch.is_fleet_peer(pool, "fixture-bbw-peer", UID + 20)
            assert not await watch.is_fleet_peer(pool, "fixture-bbw-peer", 555)
            assert not await watch.is_fleet_peer(pool, "unknown-conn", UID + 21)
            # Личный аккаунт владельца в его же флоте: так он проверяет менеджера.
            await _acc(pool, OWNER, OWNER, "+79990560023")
            assert not await watch.is_fleet_peer(pool, "fixture-bbw-peer", OWNER)
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


@pytest.mark.asyncio
async def test_scope_and_off_routes_serve_only_the_owner(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import account_business_bot as bb
    from services import mini_app_api, mini_app_business_bot, operation_bus
    from services.mini_app_auth import make_token
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: KEY)
    submitted: list = []

    async def _submit(pool, owner, op_type, params, **kw):
        submitted.append((owner, params))
        return 4242
    monkeypatch.setattr(operation_bus, "submit", _submit)

    pool = await _pool()
    try:
        await _clean(pool)
        a = await _acc(pool, OWNER, UID + 30, "+79990560030")
        foreign = await _acc(pool, OTHER, UID + 31, "+79990560031")
        await bb.set_status(pool, a, bb.CONNECTED, "", can_reply=True, connection_id="fixture-bbw-r")
        await bb.set_status(pool, foreign, bb.CONNECTED, "", can_reply=True)
        app = web.Application()
        mini_app_business_bot.setup_routes(app, pool)
        hdr = {"Authorization": f"Bearer {make_token(OWNER, KEY)}"}
        async with TestClient(TestServer(app)) as c:
            r = await c.post(f"/api/miniapp/account/{a}/business_bot/scope",
                             json={"scope": "strangers"}, headers=hdr)
            body = await r.json()
            assert r.status == 200, body
            assert body["op_id"] == 4242 and body["business_bot"]["scope"] == "strangers"
            assert (await _row(pool, a))["scope"] == "strangers"
            r = await c.post(f"/api/miniapp/account/{a}/business_bot/scope",
                             json={"scope": "everyone"}, headers=hdr)
            assert r.status == 400
            r = await c.post(f"/api/miniapp/account/{foreign}/business_bot/scope",
                             json={"scope": "new"}, headers=hdr)
            assert r.status == 404
            assert (await _row(pool, foreign))["scope"] == "all"
            r = await c.post(f"/api/miniapp/account/{foreign}/business_bot/off", headers=hdr)
            assert r.status == 404
            # Выбор переподключил бота («Подключается»); исполнитель вернул бы
            # «Подключён» — здесь его нет, ставим руками.
            await bb.set_status(pool, a, bb.CONNECTED, "", can_reply=True)
            r = await c.post(f"/api/miniapp/account/{a}/business_bot/off", headers=hdr)
            assert r.status == 200
            assert submitted[-1] == (OWNER, {"account_ids": [a], "action": "off"})
            assert (await _row(pool, a))["status"] == bb.CONNECTED, (
                "статус меняет исполнитель, а не постановка в очередь")
    finally:
        await _clean(pool)
        await pool.close()
