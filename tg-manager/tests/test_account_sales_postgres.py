"""Менеджер продаж на подключённом аккаунте — на НАСТОЯЩЕМ Postgres.

Назначение аккаунту (свой живой аккаунт, один менеджер на аккаунт, приём
сообщений включается и возвращается как было), полный ход продавца под ключом
-account_id и передача диалога человеку, когда владелец ответил сам.
Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_555_001, 990_555_002


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _clean(pool):
    for t in ("bot_sales_dialogs", "bot_sales_orders", "bot_sales_personas",
              "virtual_managers", "tg_accounts"):
        await pool.execute(f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])",
                           [_OWNER, _OTHER])


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _account(pool, owner, *, listening=False, session="s"):
    return int(await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, listener_enabled, "
        "username) VALUES ($1, $2, $3, TRUE, $4, 'shop_acc') RETURNING id",
        owner, f"+7999{owner % 100000:05d}{int(listening)}", session, listening))


async def _listening(pool, acc):
    return await pool.fetchval("SELECT listener_enabled FROM tg_accounts WHERE id=$1", acc)


def test_назначение_аккаунту_и_снятие_возвращают_приём_как_было():
    from services import bot_sales_persona as bsp

    async def body():
        pool = await _pool()
        try:
            acc = await _account(pool, _OWNER)
            alien = await _account(pool, _OTHER)
            p = await bsp.create_persona(pool, _OWNER, "Ника")
            assert await bsp.assign_to_account(pool, p["id"], _OWNER, alien) is None, \
                "чужой аккаунт назначить нельзя"
            r = await bsp.assign_to_account(
                pool, p["id"], _OWNER, acc, account_all_dms=False,
                account_chats="@Shop_Chat\n-1001234")
            assert r["account_id"] == acc and r["account_listener_set"]
            chats = r["account_chats"]
            assert (json.loads(chats) if isinstance(chats, str) else chats) == \
                ["shop_chat", "-1001234"]
            assert r["account_all_dms"] is False
            assert await _listening(pool, acc) is True, "менеджеру нужен приём сообщений"
            got = await bsp.get_persona_for_account(pool, acc)
            assert got["id"] == p["id"]

            # Второй менеджер на тот же аккаунт вытесняет первого.
            p2 = await bsp.create_persona(pool, _OWNER, "Вера")
            r2 = await bsp.assign_to_account(pool, p2["id"], _OWNER, acc)
            assert r2["account_listener_set"], "отметку «включили мы» наследует новая персона"
            assert (await bsp.get_persona(pool, p["id"]))["account_id"] is None
            assert (await bsp.get_persona_for_account(pool, acc))["id"] == p2["id"]

            assert await bsp.unassign_from_account(pool, p2["id"], _OWNER)
            assert await _listening(pool, acc) is False, "включали мы — вернули как было"
            assert await bsp.get_persona_for_account(pool, acc) is None
        finally:
            await _clean(pool)
            await pool.close()
    _run(body())


def test_приём_включённый_раньше_не_выключается():
    from services import bot_sales_persona as bsp

    async def body():
        pool = await _pool()
        try:
            acc = await _account(pool, _OWNER, listening=True)
            p = await bsp.create_persona(pool, _OWNER, "Ника")
            r = await bsp.assign_to_account(pool, p["id"], _OWNER, acc)
            assert r["account_listener_set"] is False
            await bsp.unassign_from_account(pool, p["id"], _OWNER)
            assert await _listening(pool, acc) is True

            # Включили мы, но аккаунт ещё и виртуальный менеджер CRM — не трогаем.
            acc2 = await _account(pool, _OWNER)
            await bsp.assign_to_account(pool, p["id"], _OWNER, acc2)
            await pool.execute("INSERT INTO virtual_managers(owner_id, account_id) "
                               "VALUES ($1, $2)", _OWNER, acc2)
            assert await bsp.delete_persona(pool, p["id"], _OWNER)
            assert await _listening(pool, acc2) is True
        finally:
            await _clean(pool)
            await pool.close()
    _run(body())


def test_ход_продавца_под_ключом_аккаунта_и_ответ_владельца(monkeypatch):
    from services import account_sales as acs
    from services import bot_sales_persona as bsp

    async def _fake(persona, messages):
        return "Конечно, расскажу", {"providers": ["x"], "provider": "x", "model": "m",
                                     "errors": [], "latency_ms": 1}
    from services import ai_gateway as local_gateway
    monkeypatch.setattr(local_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(bsp, "_run_completion", _fake)

    async def body():
        pool = await _pool()
        try:
            acc = await _account(pool, _OWNER)
            p = await bsp.create_persona(pool, _OWNER, "Ника")
            persona = await bsp.assign_to_account(pool, p["id"], _OWNER, acc)
            key = acs.account_key(acc)
            r = await bsp.handle_incoming(pool, key, _OWNER, 501, "что у вас есть?",
                                          name="Оля", persona=persona)
            assert r["reply"] and not r["silent"]
            d = await pool.fetchrow("SELECT * FROM bot_sales_dialogs WHERE bot_id=$1 "
                                    "AND customer_chat_id=501", key)
            assert d and d["owner_id"] == _OWNER and d["persona_id"] == p["id"]
            assert await bsp.handle_incoming(pool, key, _OWNER, 501, "привет") is None, \
                "по ключу аккаунта бота нет: без персоны аккаунта ход не делается"

            # Владелец ответил клиенту сам — диалог у человека, менеджер молчит.
            await acs._mark_human_took_over(pool, _OWNER, acc, 501)
            r2 = await bsp.handle_incoming(pool, key, _OWNER, 501, "а доставка?",
                                           persona=persona)
            assert r2["silent"]
            # Владелец начал разговор первым — диалог сразу у человека.
            await acs._mark_human_took_over(pool, _OWNER, acc, 777)
            d2 = await pool.fetchrow("SELECT handed_off, persona_id FROM bot_sales_dialogs "
                                     "WHERE bot_id=$1 AND customer_chat_id=777", key)
            assert d2["handed_off"] and d2["persona_id"] == p["id"]
            acs._reset_for_tests()
            assert (await acs.accounts_for_owner(pool, _OWNER))[0]["id"] == acc
            assert await acs.accounts_for_owner(pool, _OTHER) == []
        finally:
            await _clean(pool)
            await pool.close()
    _run(body())


def test_бизнес_бот_флота_находит_аккаунт_и_контакты():
    """Запросы пути через бизнес-бота — на настоящей схеме."""
    from services import account_sales as acs
    from services import bot_sales_persona as bsp

    async def body():
        pool = await _pool()
        try:
            acc = await _account(pool, _OWNER)
            await pool.execute("UPDATE tg_accounts SET tg_user_id=$2 WHERE id=$1", acc, 990_555_777)
            await pool.execute(
                "INSERT INTO account_business_bot(account_id, status, can_reply, connection_id) "
                "VALUES ($1, 'connected', TRUE, 'conn-pg-1')", acc)
            got = await acs.business_account(pool, "conn-pg-1")
            assert got["account_id"] == acc and got["owner_id"] == _OWNER
            assert got["tg_user_id"] == 990_555_777 and got["can_reply"]
            assert await acs.business_account(pool, "чужое") is None

            p = await bsp.create_persona(pool, _OWNER, "Ника")
            await bsp.assign_to_account(pool, p["id"], _OWNER, acc)
            acs._reset_for_tests()
            persona = await acs.persona_for_account(pool, acc)
            assert persona["_business"] == {"connection_id": "conn-pg-1"}

            cid = await pool.fetchval(
                "INSERT INTO unified_contacts(owner_id, telegram_user_id, first_name) "
                "VALUES ($1, 4242, 'Друг') RETURNING id", _OWNER)
            await pool.execute("INSERT INTO contact_sources(contact_id, account_id) VALUES ($1, $2)",
                               cid, acc)
            assert await acs.is_account_contact(pool, acc, 4242)
            assert not await acs.is_account_contact(pool, acc, 4343)

            rows = await acs.accounts_for_owner(pool, _OWNER)
            assert rows[0]["status_lines"][0].startswith("✅ Личные сообщения")
        finally:
            await pool.execute("DELETE FROM contact_sources WHERE account_id IN "
                               "(SELECT id FROM tg_accounts WHERE owner_id=$1)", _OWNER)
            await pool.execute("DELETE FROM unified_contacts WHERE owner_id=$1", _OWNER)
            await _clean(pool)
            await pool.close()
    _run(body())
