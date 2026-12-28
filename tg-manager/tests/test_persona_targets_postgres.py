"""Один менеджер продаж — на нескольких ботах и аккаунтах, на НАСТОЯЩЕМ Postgres.

Владелец жаловался: «не могу добавить менеджера сразу нескольким ботам или
аккаунтам». Проверяем: менеджер отвечает в каждом отмеченном боте и аккаунте
от его имени, бот у менеджера по-прежнему один (отметили чужой — перешёл),
приём сообщений аккаунта включается и возвращается как было.
Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER = 990_556_001
B1, B2, B3 = 990_556_101, 990_556_102, 990_556_103


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    for t in ("bot_sales_personas", "tg_accounts"):
        await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", _OWNER)
    return pool


async def _account(pool, n):
    return int(await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, listener_enabled, "
        "username) VALUES ($1, $2, 's', TRUE, FALSE, 'acc') RETURNING id",
        _OWNER, f"+7998556{n:04d}"))


async def _listening(pool, acc):
    return await pool.fetchval("SELECT listener_enabled FROM tg_accounts WHERE id=$1", acc)


def test_один_менеджер_на_нескольких_ботах():
    from services import bot_sales_persona as bsp
    from services import persona_targets as pt

    async def body():
        pool = await _pool()
        try:
            p1 = (await bsp.create_persona(pool, _OWNER, "Анна"))["id"]
            p2 = (await bsp.create_persona(pool, _OWNER, "Борис"))["id"]
            assert await pt.set_bots(pool, p1, _OWNER, [B1, B2, B3]) == [B1, B2, B3]
            for b in (B1, B2, B3):
                got = await bsp.get_persona_for_bot(pool, b)
                assert got["id"] == p1 and got["bot_id"] == b, "отвечает от имени этого бота"
            assert (await pt.targets(pool, p1))["bot_ids"] == [B1, B2, B3]

            # Второй менеджер забирает основной бот первого: первым у Анны
            # становится следующий, а не «без бота».
            await pt.set_bots(pool, p2, _OWNER, [B1])
            assert (await bsp.get_persona_for_bot(pool, B1))["id"] == p2
            assert (await pt.targets(pool, p1))["bot_ids"] == [B2, B3]
            assert (await bsp.get_persona(pool, p1))["bot_id"] == B2

            # И добавленный бот тоже можно забрать.
            await pt.set_bots(pool, p2, _OWNER, [B1, B3])
            assert (await bsp.get_persona_for_bot(pool, B3))["id"] == p2
            assert (await pt.targets(pool, p1))["bot_ids"] == [B2]

            # Обычное назначение (мастер) забирает и добавленный бот.
            await bsp.assign_to_bot(pool, p1, _OWNER, B3)
            assert (await bsp.get_persona_for_bot(pool, B3))["id"] == p1
            assert (await pt.targets(pool, p2))["bot_ids"] == [B1]

            # Снять всё.
            await pt.set_bots(pool, p1, _OWNER, [])
            assert await bsp.get_persona_for_bot(pool, B2) is None
            assert (await pt.targets(pool, p1))["bot_ids"] == []
        finally:
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
            await pool.close()

    _run(body())


def test_один_менеджер_на_нескольких_аккаунтах():
    from services import bot_sales_persona as bsp
    from services import persona_targets as pt

    async def body():
        pool = await _pool()
        try:
            a1, a2, a3 = [await _account(pool, n) for n in (1, 2, 3)]
            p1 = (await bsp.create_persona(pool, _OWNER, "Анна"))["id"]
            p2 = (await bsp.create_persona(pool, _OWNER, "Борис"))["id"]
            assert await pt.set_accounts(pool, p1, _OWNER, [a1, a2],
                                         account_all_dms=False, account_chats=["shop"]) == [a1, a2]
            for a in (a1, a2):
                got = await bsp.get_persona_for_account(pool, a)
                assert got["id"] == p1 and got["account_id"] == a
                assert got["account_all_dms"] is False, "настройки общие для всех аккаунтов"
                assert await _listening(pool, a) is True
            assert await _listening(pool, a3) is False

            # Чужой или неживой аккаунт — ничего не меняем.
            assert await pt.set_accounts(pool, p1, _OWNER, [a1, 1]) is None
            assert (await pt.targets(pool, p1))["account_ids"] == [a1, a2]

            # Убрали галочку — приём вернулся как было.
            await pt.set_accounts(pool, p1, _OWNER, [a1])
            assert await _listening(pool, a2) is False
            assert await bsp.get_persona_for_account(pool, a2) is None

            # Второй менеджер забирает аккаунт — приём не выключается.
            await pt.set_accounts(pool, p1, _OWNER, [a1, a2])
            await pt.set_accounts(pool, p2, _OWNER, [a3, a2])
            assert (await bsp.get_persona_for_account(pool, a2))["id"] == p2
            assert await _listening(pool, a2) is True
            assert (await pt.targets(pool, p1))["account_ids"] == [a1]
            await pt.set_accounts(pool, p2, _OWNER, [a3])
            assert await _listening(pool, a2) is False, "включали мы — мы и выключили"

            # Удаление менеджера возвращает приём всем его аккаунтам.
            await pt.set_accounts(pool, p1, _OWNER, [a1, a2])
            assert await bsp.delete_persona(pool, p1, _OWNER)
            assert await _listening(pool, a1) is False
            assert await _listening(pool, a2) is False
            assert await _listening(pool, a3) is True
        finally:
            await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _OWNER)
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", _OWNER)
            await pool.close()

    _run(body())
