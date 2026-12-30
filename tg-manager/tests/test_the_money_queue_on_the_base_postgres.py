"""Очередь по деньгам на НАСТОЯЩЕМ Postgres.

`queue` склеивает три чтения: ждущие диалоги, живую заявку и средний заказ за
90 дней. Что отвеченный диалог из очереди уходит, что заявка клиента бьёт
средний заказ и что чужие диалоги в очередь не попадают, видно только на
живых строках.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_996_901
_OTHER = 990_996_902
_BOT = 7_996_901


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    for owner in (_ME, _OTHER):
        await pool.execute("DELETE FROM bot_sales_orders WHERE owner_id=$1", owner)
        await pool.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", owner)
        await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", _ME)


async def _persona(pool, owner):
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name,"
        " is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_queue',"
        "'Синтетический бот',TRUE) ON CONFLICT (bot_id) DO NOTHING", _BOT, _ME)
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency) "
        "VALUES($1,$2,'Синтетический продавец','UAH') RETURNING id", owner, _BOT)


async def _dialog(pool, owner, pid, chat_id, *, last_role="user", ago_min=30):
    history = json.dumps([
        {"role": "user", "content": "Сколько стоит?"},
        {"role": last_role, "content": "Отвечаю" if last_role == "assistant"
         else "Ну что?"},
    ], ensure_ascii=False)
    await pool.execute(
        "INSERT INTO bot_sales_dialogs(owner_id, persona_id, bot_id,"
        " customer_chat_id, history, last_at, handed_off)"
        " VALUES($1,$2,$3,$4,$5::jsonb, now() - make_interval(mins => $6), TRUE)",
        owner, pid, _BOT, int(chat_id), history, int(ago_min))


def test_отвеченный_диалог_в_очередь_не_идёт():
    from services import money_queue as mq

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _dialog(pool, _ME, pid, 601_001, last_role="user")
            await _dialog(pool, _ME, pid, 601_002, last_role="assistant")
            rows = await mq.queue(pool, _ME)
            chats = {r["chat_id"] for r in rows}
            assert 601_001 in chats
            assert 601_002 not in chats, "деньги не горят, когда человек ответил"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_живая_заявка_бьёт_средний_заказ():
    from services import money_queue as mq

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _dialog(pool, _ME, pid, 601_003)
            await pool.execute(
                "INSERT INTO bot_sales_orders(owner_id, persona_id, bot_id,"
                " customer_chat_id, total_cents, currency, status)"
                " VALUES($1,$2,$3,$4,777700,'UAH','new')",
                _ME, pid, _BOT, 601_003)
            row = next(r for r in await mq.queue(pool, _ME)
                       if r["chat_id"] == 601_003)
            assert row["source"] == "order"
            assert row["value_cents"] == 777_700
            assert row["currency"] == "UAH"
            assert row["burn_cents"] > 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужие_диалоги_в_очередь_не_попадают():
    from services import money_queue as mq

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _OTHER)
            await _dialog(pool, _OTHER, pid, 601_004)
            assert await mq.queue(pool, _ME) == []
            assert [r["chat_id"] for r in await mq.queue(pool, _OTHER)] == [601_004]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_свежий_диалог_ещё_не_в_очереди():
    from services import money_queue as mq

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _dialog(pool, _ME, pid, 601_005, ago_min=0)
            assert await mq.queue(pool, _ME) == []
            now = datetime.now(timezone.utc) + timedelta(minutes=mq.MIN_MINUTES + 5)
            assert [r["chat_id"] for r in await mq.queue(pool, _ME, now)] == [601_005]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
