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
