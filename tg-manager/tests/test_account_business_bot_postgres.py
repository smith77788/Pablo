"""Бизнес-бот аккаунтов флота на настоящей базе.

Что держим:
  • новый аккаунт ставит операцию business_bot_connect и статус «подключается»,
    переимпорт того же аккаунта вторую не ставит;
  • business_connection от аккаунта ФЛОТА пишет статус в его карточку и НЕ
    заводит Хранилище: ни строки business_connections, ни сообщения в чат
    самого аккаунта, ни запроса getBusinessConnection на каждое его сообщение;
  • личный аккаунт владельца (tg_user_id == owner_id) остаётся Хранилищем;
  • карточка аккаунта отдаёт блок «Бизнес-бот» только своему владельцу.
"""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

OWNER = 880531
OTHER = 880532
FLEET_UID = 7_770_531
CONN = "fixture-business-bot-fleet"


async def _anoop(*a, **k):
    return None


async def _pool():
    import asyncpg
    return await asyncpg.create_pool(DSN, min_size=1, max_size=4)


async def _clean(pool):
    await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])",
                       [OWNER, OTHER])
    await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])",
                       [OWNER, OTHER])
    await pool.execute("DELETE FROM business_connections WHERE connection_id LIKE 'fixture-business-bot%'")
    await pool.execute("DELETE FROM platform_users WHERE user_id=$1", FLEET_UID)
    await pool.execute(
        "DELETE FROM business_bot_identities WHERE tg_user_id BETWEEN $1 AND $2",
        FLEET_UID, FLEET_UID + 1000)


def test_new_account_schedules_once(monkeypatch):
    from database import db
    import services.token_vault as tv
    import services.contacts_hub.device_sync as ds

    monkeypatch.setattr(tv, "encrypt_token", lambda s: s)
    monkeypatch.setattr(db, "record_phone_link", _anoop)
    monkeypatch.setattr(ds, "schedule_for_new_account", _anoop)

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            acc_id = await db.add_tg_account(
                pool, owner_id=OWNER, phone="+79990531001", session_str="S1",
                tg_user_id=FLEET_UID, first_name="Флот", username="fleet")
            ops = await pool.fetch(
                "SELECT params FROM operation_queue WHERE owner_id=$1 "
                "AND op_type='business_bot_connect'", OWNER)
            assert len(ops) == 1, "новый аккаунт не поставил подключение бизнес-бота"
            assert str(acc_id) in str(ops[0]["params"])
            st = await pool.fetchval(
                "SELECT status FROM account_business_bot WHERE account_id=$1", acc_id)
            assert st == "pending"
            # Переимпорт той же личности — вторую операцию не ставит.
            again = await db.add_tg_account(
                pool, owner_id=OWNER, phone="+79990531001", session_str="S2",
                tg_user_id=FLEET_UID, first_name="Флот", username="fleet")
            assert again == acc_id
            n = await pool.fetchval(
                "SELECT count(*) FROM operation_queue WHERE owner_id=$1 "
                "AND op_type='business_bot_connect'", OWNER)
            assert n == 1, "переимпорт поставил подключение второй раз"
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def _event(user_id, *, enabled=True, can_reply=True, conn=CONN):
    return N(id=conn, user=N(id=user_id), user_chat_id=user_id, is_enabled=enabled,
             can_reply=can_reply, rights=N(can_reply=can_reply,
                                           model_dump=lambda **k: {"can_reply": can_reply}))


def test_fleet_connection_goes_to_the_card_not_the_vault():
    from bot.handlers import business_vault as handler
    from services import account_business_bot as bb
    from services import vault_service as vault

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            acc_id = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES ($1, '+79990531002', 'x', $2) RETURNING id", OWNER, FLEET_UID)
            bot = N(send_message=AsyncMock(), get_business_connection=AsyncMock())
            await handler.on_business_connection(_event(FLEET_UID), bot, pool)

            row = await pool.fetchrow(
                "SELECT status, can_reply, connection_id FROM account_business_bot "
                "WHERE account_id=$1", acc_id)
            assert row and row["status"] == bb.CONNECTED and row["can_reply"] is True
            assert row["connection_id"] == CONN
            assert not await pool.fetchval(
                "SELECT 1 FROM business_connections WHERE connection_id=$1", CONN), (
                "аккаунт флота завёл Хранилище под своим id")
            bot.send_message.assert_not_called()

            # Сообщение по подключению флота: Telegram не спрашиваем, в архив не пишем.
            assert await vault.recover_connection(pool, bot, CONN) is False
            bot.get_business_connection.assert_not_called()
            async with vault.admit_business_event(pool, CONN, bot) as (_db, owner):
                assert owner is None

            # Отключили бота на аккаунте — карточка это видит.
            await handler.on_business_connection(_event(FLEET_UID, enabled=False), bot, pool)
            st = await pool.fetchval(
                "SELECT status FROM account_business_bot WHERE account_id=$1", acc_id)
            assert st == bb.DISABLED
            bot.send_message.assert_not_called()

            # Карточка — только своему владельцу.
            assert bb.describe(await bb.get_status(pool, OWNER, acc_id))["status"] == bb.DISABLED
            assert await bb.get_status(pool, OTHER, acc_id) is None
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_owner_own_account_stays_a_vault():
    """Свой аккаунт владельца (и любой пользователь бота) — по-прежнему Хранилище."""
    from bot.handlers import business_vault as handler

    async def go():
        pool = await _pool()
        conn = "fixture-business-bot-own"
        try:
            await _clean(pool)
            await pool.execute(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES ($1, '+79990531003', 'x', $1)", OWNER)
            bot = N(send_message=AsyncMock())
            await handler.on_business_connection(_event(OWNER, conn=conn), bot, pool)
            assert await pool.fetchval(
                "SELECT owner_id FROM business_connections WHERE connection_id=$1", conn) == OWNER
            bot.send_message.assert_called_once()

            # Аккаунт чужого флота, который сам пользуется ботом, — тоже Хранилище.
            await pool.execute(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES ($1, '+79990531004', 'x', $2)", OTHER, FLEET_UID)
            await pool.execute(
                "INSERT INTO platform_users(user_id) VALUES ($1) ON CONFLICT DO NOTHING",
                FLEET_UID)
            conn2 = "fixture-business-bot-user"
            await handler.on_business_connection(_event(FLEET_UID, conn=conn2), bot, pool)
            assert await pool.fetchval(
                "SELECT owner_id FROM business_connections WHERE connection_id=$1",
                conn2) == FLEET_UID
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_bulk_summary_counts_only_what_the_button_will_connect():
    from services import account_business_bot as bb

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            ids = []
            for n in range(7):
                ids.append(await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                    "VALUES ($1, $2, 'x', $3) RETURNING id",
                    OWNER, f"+7999053110{n}", FLEET_UID + 100 + n))
            off = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active) "
                "VALUES ($1, '+79990531199', 'x', FALSE) RETURNING id", OWNER)
            await pool.execute(
                "INSERT INTO tg_accounts(owner_id, phone, session_str) "
                "VALUES ($1, '+79990531198', 'x')", OTHER)
            # 0 — без статуса, 1 — ошибка, 2 — подключён, 3 — нет Premium,
            # 4 — в очереди, 5 — отключён руками, 6 — пауза Telegram.
            for acc, st in zip(ids[1:], [bb.ERROR, bb.CONNECTED, bb.NO_PREMIUM,
                                          bb.PENDING, bb.DISABLED, bb.FLOOD]):
                await bb.set_status(pool, acc, st)
            s = await bb.bulk_summary(pool, OWNER)
            # «Нет Premium» (3) кнопка берёт снова: бизнес-бот подключается и без него.
            assert s["ids"] == [ids[0], ids[1], ids[3], ids[6]]
            assert s["to_connect"] == 4 and s["active"] == 7 and off not in s["ids"]
            assert (s["connected"], s["no_premium"], s["pending"]) == (1, 1, 1)
            # Остановленная операция не оставляет «подключается» навсегда.
            await bb.release_pending(pool, [ids[4], ids[2]], "остановлено")
            assert await pool.fetchval(
                "SELECT status FROM account_business_bot WHERE account_id=$1", ids[4]) == bb.ERROR
            assert await pool.fetchval(
                "SELECT status FROM account_business_bot WHERE account_id=$1", ids[2]) == bb.CONNECTED
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_self_heal_reschedules_and_gives_up_after_the_limit():
    from services import account_business_bot as bb

    class _Bot:
        async def get_me(self):
            return N(id=1, username="infragram_bot", can_connect_to_business=True)

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            a, b = [await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES ($1, $2, 'x', $3) RETURNING id", OWNER, ph, uid)
                for ph, uid in (("+79990531201", FLEET_UID + 201),
                                ("+79990531202", FLEET_UID + 202))]
            await bb.set_status(pool, a, bb.FLOOD, "пауза", flood_wait=30)
            row = await pool.fetchrow(
                "SELECT attempts, retry_at > now() AS later FROM account_business_bot "
                "WHERE account_id=$1", a)
            assert row["attempts"] == 1 and row["later"], "пауза не запланировала повтор"
            await bb.set_status(pool, b, bb.BOT_NOT_BUSINESS, None)
            # Время повтора пришло.
            await pool.execute(
                "UPDATE account_business_bot SET retry_at=now()-interval '1 minute' "
                "WHERE account_id=$1", a)
            n = await bb.sweep_once(pool, _Bot())
            assert n == 2, f"сторож поставил {n} вместо 2 (повтор и бизнес-режим включён)"
            sts = {r["account_id"]: r["status"] for r in await pool.fetch(
                "SELECT account_id, status FROM account_business_bot WHERE account_id=ANY($1)",
                [a, b])}
            assert sts == {a: bb.PENDING, b: bb.PENDING}
            assert await pool.fetchval(
                "SELECT count(*) FROM operation_queue WHERE owner_id=$1 "
                "AND op_type='business_bot_connect'", OWNER) == 2
            # Попытки кончились — сам больше не повторяет, ждёт человека.
            for _ in range(bb.MAX_AUTO_ATTEMPTS):
                await bb.set_status(pool, a, bb.ERROR, "сбой")
            assert await pool.fetchval(
                "SELECT retry_at FROM account_business_bot WHERE account_id=$1", a) is None
            # Подключился — счётчик обнулён.
            await bb.set_status(pool, a, bb.CONNECTED, "")
            assert await pool.fetchval(
                "SELECT attempts FROM account_business_bot WHERE account_id=$1", a) == 0
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_reimport_connects_only_an_account_without_the_bot():
    from services import account_business_bot as bb

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            a = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES ($1, '+79990531301', 'x', $2) RETURNING id", OWNER, FLEET_UID + 301)
            assert await bb.schedule_if_not_connected(pool, OWNER, a), (
                "аккаунт без статуса (добавлен до бизнес-бота) не подключён при переимпорте")
            await bb.set_status(pool, a, bb.CONNECTED, "")
            assert await bb.schedule_if_not_connected(pool, OWNER, a) is None
            await bb.set_status(pool, a, bb.DISABLED, None)
            assert await bb.schedule_if_not_connected(pool, OWNER, a) is None, (
                "бота, снятого на аккаунте руками, переимпорт поставил заново")
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_account_removed_from_infragram_does_not_become_a_vault():
    """Удалили аккаунт из Infragram — бот на самом аккаунте остался. Его
    переписка не должна стать Хранилищем под id аккаунта."""
    from bot.handlers import business_vault as handler
    from services import vault_service as vault

    uid = FLEET_UID + 401
    conn = "fixture-business-bot-orphan"

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            await pool.execute(
                "DELETE FROM business_connections WHERE connection_id=$1", conn)
            acc = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES ($1, '+79990531401', 'x', $2) RETURNING id", OWNER, uid)
            bot = N(send_message=AsyncMock(),
                    get_business_connection=AsyncMock(return_value=N(
                        user=N(id=uid), user_chat_id=uid, is_enabled=True,
                        rights=N(can_reply=True, model_dump=lambda **k: {}))))
            await handler.on_business_connection(_event(uid, conn=conn), bot, pool)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", acc)
            # Сообщение после удаления: Хранилище его не принимает.
            assert await vault.recover_connection(pool, bot, conn) is False
            async with vault.admit_business_event(pool, conn, bot) as (_db, owner):
                assert owner is None
            # И повторный business_connection (бот переподключён) — тоже нет.
            await handler.on_business_connection(_event(uid, conn=conn), bot, pool)
            assert not await pool.fetchval(
                "SELECT 1 FROM business_connections WHERE connection_id=$1", conn)
            bot.send_message.assert_not_called()
        finally:
            await pool.execute(
                "DELETE FROM business_connections WHERE connection_id=$1", conn)
            await _clean(pool)
            await pool.close()

    asyncio.run(go())


def test_executor_writes_the_journal_and_statuses_on_a_real_base(monkeypatch):
    """Весь путь исполнителя на настоящей базе: строка журнала по каждому
    аккаунту, статус в карточке, итог операции и личность флота."""
    from services import account_business_bot as bb
    from services import op_worker as ow
    from services.op_drivers import business_bot as drv

    async def _fake_connect(session, acc, username, **kw):
        if acc["phone"].endswith("1"):
            return {"status": bb.CONNECTED, "reason": "", "flood_wait": 0}
        return {"status": bb.FLOOD, "reason": "Telegram попросил паузу 30 с.",
                "flood_wait": 30}

    async def _no_pause():
        return None

    async def _no_flood(*a, **k):
        return None
    monkeypatch.setattr(bb, "connect", _fake_connect)
    monkeypatch.setattr(drv, "_business_bot_pause", _no_pause)
    from services import flood_engine
    monkeypatch.setattr(flood_engine, "record_flood", _no_flood)

    class _Bot:
        async def get_me(self):
            return N(id=1, username="infragram_bot", can_connect_to_business=True)

    async def go():
        pool = await _pool()
        try:
            await _clean(pool)
            a = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES ($1, '+79990531501', 'x', $2) RETURNING id", OWNER, FLEET_UID + 501)
            b = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id) "
                "VALUES ($1, '+79990531502', 'x', $2) RETURNING id", OWNER, FLEET_UID + 502)
            op_id = await bb.schedule(pool, OWNER, [a, b])
            assert op_id
            res = await ow._exec_business_bot_connect(
                pool, _Bot(), op_id, OWNER, {"account_ids": [a, b]})
            assert res["status"] == "partial" and res["ok"] == 1, res
            logs = {r["target"]: r["status"] for r in await pool.fetch(
                "SELECT target, status FROM operation_log WHERE op_id=$1", op_id)}
            assert logs == {f"account:{a}": "ok", f"account:{b}": "error"}, logs
            sts = {r["account_id"]: (r["status"], r["retry"]) for r in await pool.fetch(
                "SELECT account_id, status, retry_at IS NOT NULL AS retry "
                "FROM account_business_bot WHERE account_id=ANY($1)", [a, b])}
            assert sts[a] == (bb.CONNECTED, False)
            assert sts[b] == (bb.FLOOD, True), "пауза Telegram не поставила повтор"
            assert await pool.fetchval(
                "SELECT 1 FROM business_bot_identities WHERE tg_user_id=$1", FLEET_UID + 501)
        finally:
            await _clean(pool)
            await pool.close()

    asyncio.run(go())
