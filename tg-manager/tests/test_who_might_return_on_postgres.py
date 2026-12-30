"""Риск возврата на НАСТОЯЩЕМ Postgres: цитата и адрес переписки на месте.

Что цитата достаётся из живой истории диалога, что закрытый заказ в список не
идёт и что чужой заказ не виден, проверяется только на живых строках.
ДАННЫЕ СИНТЕТИЧЕСКИЕ.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_998_001
_OTHER = 990_998_002
_CHAT = [881_001]


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    owners = [_ME, _OTHER]
    await pool.execute(
        "DELETE FROM bot_sales_orders WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM bot_sales_dialogs WHERE owner_id = ANY($1::bigint[])", owners)


async def _pair(pool, owner, said, *, status="new"):
    _CHAT[0] += 1
    chat = _CHAT[0]
    bot = -int(owner)
    await pool.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, customer_chat_id,"
        " customer_name, items, status, created_at)"
        " VALUES($1,$2,$3,'Синтетик','[]'::jsonb,$4, now() - INTERVAL '1 day')",
        int(owner), bot, chat, status)
    await pool.execute(
        "INSERT INTO bot_sales_dialogs(owner_id, bot_id, customer_chat_id,"
        " history, last_at) VALUES($1,$2,$3,$4::jsonb, now())",
        int(owner), bot, chat,
        json.dumps([{"role": "user", "content": said}], ensure_ascii=False))
    return bot, chat


def test_citata_i_adres_perepiski_na_meste():
    async def body():
        from services import crm_return_risk as rr
        pool = await _pool()
        try:
            bot, chat = await _pair(pool, _ME, "а можно вернуть, если не подойдёт?")
            rows = await rr.for_owner(pool, _ME)
            assert len(rows) == 1, rows
            row = rows[0]
            assert "вернуть" in row["quote"]
            assert (row["bot_id"], row["chat_id"]) == (bot, chat)
            assert row["name"] == "Синтетик" and row["status"] == "new"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_zakrytyi_zakaz_v_spisok_ne_idet():
    async def body():
        from services import crm_return_risk as rr
        pool = await _pool()
        try:
            await _pair(pool, _ME, "можно вернуть?", status="done")
            assert await rr.for_owner(pool, _ME) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_bez_somneniya_zakaz_ne_popadaet():
    async def body():
        from services import crm_return_risk as rr
        pool = await _pool()
        try:
            await _pair(pool, _ME, "вернусь к вам завтра, спасибо")
            assert await rr.for_owner(pool, _ME) == [], (
                "«вернусь к вам» — не про возврат товара")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhoi_zakaz_ne_viden():
    async def body():
        from services import crm_return_risk as rr
        pool = await _pool()
        try:
            await _pair(pool, _OTHER, "а вдруг не подойдёт?")
            assert await rr.for_owner(pool, _ME) == []
            assert await rr.for_owner(pool, _OTHER), "своему владельцу виден"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
