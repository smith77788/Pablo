"""Прогноз закупки на НАСТОЯЩЕМ Postgres: считается по живым заказам.

Что скорость продаж берётся из неотменённых заказов за месяц, что товар без
указанного остатка в прогноз не попадает и что чужие заказы в чужой прогноз
не идут, проверяется только на живых строках. ДАННЫЕ СИНТЕТИЧЕСКИЕ.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_901
_OTHER = 990_997_902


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
        "DELETE FROM bot_sales_products WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[])", owners)


async def _persona(pool, owner):
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, name, is_active)"
        " VALUES($1,'Синтетик',TRUE) RETURNING id", int(owner))


async def _product(pool, owner, persona_id, name, stock):
    await pool.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents,"
        " is_active, in_stock, stock_qty) VALUES($1,$2,$3,10000,TRUE,TRUE,$4)",
        int(persona_id), int(owner), name, stock)


async def _order(pool, owner, name, qty, *, status="new", days_ago=3):
    await pool.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, customer_chat_id, items,"
        " status, created_at) VALUES($1,$2,$3,$4::jsonb,$5,"
        " now() - make_interval(days => $6))",
        int(owner), -int(owner), 880_001,
        json.dumps([{"name": name, "qty": qty}], ensure_ascii=False),
        status, int(days_ago))


def test_prognoz_schitaetsya_po_zhivym_zakazam():
    async def body():
        from services import crm_stock as cs
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _product(pool, _ME, pid, "Синтет-свеча", 4)
            for _ in range(3):
                await _order(pool, _ME, "Синтет-свеча", 10)
            rep = await cs.report(pool, _ME)
            names = [i["name"] for i in rep["items"]]
            assert "Синтет-свеча" in names, rep
            item = next(i for i in rep["items"] if i["name"] == "Синтет-свеча")
            assert item["stock"] == 4
            assert item["buy"] > 0, "докупить надо, раз остатка мало"
            assert rep["tracked"] == 1 and rep["untracked"] == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_otmenennye_zakazy_ne_schitayutsya():
    async def body():
        from services import crm_stock as cs
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _product(pool, _ME, pid, "Синтет-мыло", 4)
            for _ in range(3):
                await _order(pool, _ME, "Синтет-мыло", 10, status="cancelled")
            assert await cs.report(pool, _ME) == await cs.report(pool, _ME)
            assert not (await cs.report(pool, _ME))["items"], (
                "отменённый заказ продажей не считается")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_tovar_bez_ostatka_schitaetsya_otdelno():
    async def body():
        from services import crm_stock as cs
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await _product(pool, _ME, pid, "Синтет-блокнот", None)
            for _ in range(3):
                await _order(pool, _ME, "Синтет-блокнот", 10)
            rep = await cs.report(pool, _ME)
            assert rep["items"] == [], "без остатка прогнозировать нечего"
            assert rep["untracked"] == 1 and rep["tracked"] == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhie_zakazy_v_chuzhoi_prognoz_ne_idut():
    async def body():
        from services import crm_stock as cs
        pool = await _pool()
        try:
            pid = await _persona(pool, _OTHER)
            await _product(pool, _OTHER, pid, "Чужая свеча", 4)
            for _ in range(3):
                await _order(pool, _OTHER, "Чужая свеча", 10)
            assert (await cs.report(pool, _ME))["items"] == []
            assert (await cs.report(pool, _OTHER))["items"], "своему владельцу видно"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
