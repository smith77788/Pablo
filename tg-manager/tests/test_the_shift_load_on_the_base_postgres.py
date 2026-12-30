"""Нагрузка смены на НАСТОЯЩЕМ Postgres: считается то, что видно в строках.

`shift_load.rows` опирается на `assigned_user_id`, на `prefs->>'hard'` и на
окно по `last_at`. Это SQL с фильтром внутри агрегата — проверить его можно
только на живых строках: заглушка подтвердит любой ответ.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_996_301
_OTHER = 990_996_302
_BOT = 7_996_301
_ANNA = 51_001
_BORIS = 51_002


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM bot_sales_dialogs WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", _ME)


async def _persona(pool, owner):
    """Один продавец на бота: `bsp_bot_active_uniq` второго активного не пустит."""
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name,"
        " is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_shift',"
        "'Синтетический бот',TRUE) ON CONFLICT (bot_id) DO NOTHING", _BOT, _ME)
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name) "
        "VALUES($1,$2,'Синтетический продавец') RETURNING id", owner, _BOT)


_SEQ = [0]


async def _dialog(pool, owner, user_id, *, pid, hard=False, ago_min=5):
    _SEQ[0] += 1
    await pool.execute(
        "INSERT INTO bot_sales_dialogs(owner_id, persona_id, bot_id,"
        " customer_chat_id, assigned_user_id, prefs, history, last_at)"
        " VALUES($1,$2,$3,$4,$5,$6::jsonb,'[]'::jsonb,"
        "        now() - make_interval(mins => $7))",
        owner, pid, _BOT, 556_000 + _SEQ[0], int(user_id),
        json.dumps({"hard": True} if hard else {}), int(ago_min))


def test_диалоги_и_тяжёлые_считаются_по_людям():
    from services import shift_load as sl

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _dialog(pool, _ME, _ANNA, pid=pid)
            await _dialog(pool, _ME, _ANNA, pid=pid, hard=True)
            await _dialog(pool, _ME, _BORIS, pid=pid)
            rows = {r["user_id"]: r for r in await sl.rows(pool, _ME)}
            assert rows[_ANNA]["dialogs"] == 2
            assert rows[_ANNA]["hard"] == 1
            assert rows[_BORIS]["dialogs"] == 1
            assert rows[_BORIS]["hard"] == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_вчерашние_диалоги_в_смену_не_попадают():
    from services import shift_load as sl

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _dialog(pool, _ME, _ANNA, pid=pid,
                          ago_min=(sl.WINDOW_H + 2) * 60)
            assert await sl.rows(pool, _ME) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_смена_не_видна():
    from services import shift_load as sl

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _OTHER)
            await _dialog(pool, _OTHER, _ANNA, pid=pid)
            assert await sl.rows(pool, _ME) == []
            assert [r["user_id"] for r in await sl.rows(pool, _OTHER)] == [_ANNA]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
