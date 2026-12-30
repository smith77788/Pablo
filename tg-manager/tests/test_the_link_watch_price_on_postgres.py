"""Цена поломки на НАСТОЯЩЕМ Postgres: ждут — значит ждут.

`waiting_count` — не оценка, а счёт диалогов, где последним говорил клиент.
Именно это число превращает «токен отозвали» в понятную владельцу потерю, и
проверить его можно только на живых строках.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_996_201
_OTHER = 990_996_202
_BOT = 7_996_201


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


async def _dialog(pool, owner, *, last_role):
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name, "
        "is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_watch',"
        "'Синтетический бот',TRUE) ON CONFLICT (bot_id) DO NOTHING", _BOT, _ME)
    pid = await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name) "
        "VALUES($1,$2,'Синтетический продавец') RETURNING id", owner, _BOT)
    history = json.dumps([
        {"role": "user", "content": "Здравствуйте, есть в наличии?"},
        {"role": last_role, "content": "Отвечаю" if last_role == "assistant"
         else "Ну что, есть?"},
    ], ensure_ascii=False)
    await pool.execute(
        "INSERT INTO bot_sales_dialogs(owner_id, persona_id, bot_id, "
        "customer_chat_id, history, last_at) "
        "VALUES($1,$2,$3,$4,$5::jsonb, now())",
        owner, pid, _BOT, 555_000 + pid, history)
    return pid


def test_ждущий_клиент_считается():
    from services import link_watch as lw

    async def body():
        pool = await _pool()
        try:
            await _dialog(pool, _ME, last_role="user")
            assert int(await lw.waiting_count(pool, _ME)) >= 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_отвеченный_диалог_не_считается_ждущим():
    from services import link_watch as lw

    async def body():
        pool = await _pool()
        try:
            await _dialog(pool, _ME, last_role="assistant")
            assert int(await lw.waiting_count(pool, _ME)) == 0, (
                "раздутая цена поломки так же бесполезна, как её отсутствие")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужие_ждущие_в_счёт_не_идут():
    from services import link_watch as lw

    async def body():
        pool = await _pool()
        try:
            await _dialog(pool, _OTHER, last_role="user")
            assert int(await lw.waiting_count(pool, _ME)) == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
