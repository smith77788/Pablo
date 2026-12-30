"""Сверка до отправки на НАСТОЯЩЕМ Postgres: замечание появляется и исчезает.

Проверяется то, ради чего сверка есть: ответ «есть 5 шт.» при остатке 2
получает замечание, тот же ответ при достаточном остатке — нет, и чужой
каталог в расчёт не берётся.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_995_101
_OTHER = 990_995_102
_CLIENT = 990_995_103


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM bot_sales_products WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])


async def _product(pool, owner, *, stock):
    pid = await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, name) "
        "VALUES($1,'Синтетический продавец') RETURNING id", owner)
    await pool.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, "
        "is_active, in_stock, stock_qty) "
        "VALUES($1,$2,'Пуховик зимний',400000,TRUE,TRUE,$3)", pid, owner, stock)


def test_обещанных_штук_больше_чем_в_каталоге():
    from services import crm_presend

    async def body():
        pool = await _pool()
        try:
            await _product(pool, _ME, stock=2)
            w = await crm_presend.check(
                pool, _ME, _CLIENT, "Пуховик зимний есть, отложу 5 шт.")
            assert w, "расхождение с каталогом обязано быть названо"
            assert "2" in " ".join(w)
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_когда_остатка_хватает_замечаний_нет():
    from services import crm_presend

    async def body():
        pool = await _pool()
        try:
            await _product(pool, _ME, stock=10)
            w = await crm_presend.check(
                pool, _ME, _CLIENT, "Пуховик зимний есть, отложу 5 шт.")
            assert w == [], "лишнее предупреждение мешает так же, как его отсутствие"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужой_каталог_в_расчёт_не_идёт():
    from services import crm_presend

    async def body():
        pool = await _pool()
        try:
            await _product(pool, _OTHER, stock=1)
            w = await crm_presend.check(
                pool, _ME, _CLIENT, "Пуховик зимний есть, отложу 5 шт.")
            assert w == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
