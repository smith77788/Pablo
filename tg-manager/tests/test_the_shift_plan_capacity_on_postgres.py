"""Измеренный предел человека на НАСТОЯЩЕМ Postgres.

`measured_capacity` — это группировка по часам с максимумом: именно она решает,
строится расписание вообще или нет. Заглушка подтвердит любое число; что без
закреплённых диалогов предела НЕТ (и расписание честно не строится), видно
только на живых строках.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_001
_OTHER = 990_997_002
_BOT = 7_997_001
_ANNA = 53_001


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    for owner in (_ME, _OTHER):
        await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", owner)
        await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", _ME)


async def _persona(pool, owner):
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name,"
        " is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_plan',"
        "'Синтетический бот',TRUE) ON CONFLICT (bot_id) DO NOTHING", _BOT, _ME)
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name) "
        "VALUES($1,$2,'Синтетический продавец') RETURNING id", owner, _BOT)


_SEQ = [0]


async def _dialog(pool, owner, pid, *, user_id, ago_h=2):
    _SEQ[0] += 1
    await pool.execute(
        "INSERT INTO bot_sales_dialogs(owner_id, persona_id, bot_id,"
        " customer_chat_id, assigned_user_id, history, last_at)"
        " VALUES($1,$2,$3,$4,$5,'[]'::jsonb,"
        "        date_trunc('hour', now()) - make_interval(hours => $6))",
        owner, pid, _BOT, 602_000 + _SEQ[0],
        (int(user_id) if user_id else None), int(ago_h))


def test_без_закреплённых_диалогов_предела_нет():
    from services import shift_plan as sp

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            # Диалоги есть, но ни один не закреплён за человеком.
            await _dialog(pool, _ME, pid, user_id=0)
            assert await sp.measured_capacity(pool, _ME) is None
            assert sp.plan({(0, 9): 9.0}, None, 3) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_предел_это_максимум_по_часам():
    from services import shift_plan as sp

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            for _ in range(3):
                await _dialog(pool, _ME, pid, user_id=_ANNA, ago_h=2)
            await _dialog(pool, _ME, pid, user_id=_ANNA, ago_h=5)
            assert await sp.measured_capacity(pool, _ME) == 3.0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_нагрузка_в_предел_не_идёт():
    from services import shift_plan as sp

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _OTHER)
            for _ in range(4):
                await _dialog(pool, _OTHER, pid, user_id=_ANNA, ago_h=2)
            assert await sp.measured_capacity(pool, _ME) is None
            assert await sp.measured_capacity(pool, _OTHER) == 4.0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
