"""Настройка распродажи на НАСТОЯЩЕМ Postgres: сохранилось — значит сохранилось.

Что запись доходит до базы, что час удерживается в границах и что журнал
предложений считается только по своему магазину, проверяется лишь на живых
строках. ДАННЫЕ СИНТЕТИЧЕСКИЕ: ни одно предложение никому не уходит.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_601
_OTHER = 990_997_602


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM evening_sale_offers WHERE product_id IN ("
        " SELECT pr.id FROM bot_sales_products pr JOIN bot_sales_personas p"
        "  ON p.id = pr.persona_id WHERE p.owner_id = ANY($1::bigint[]))",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])


async def _persona(pool, owner, *, cap=20):
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, name, is_active,"
        " discount_max_percent) VALUES($1,'Синтетик',TRUE,$2) RETURNING id",
        int(owner), int(cap))


async def _product(pool, persona_id, owner):
    return await pool.fetchval(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name,"
        " price_cents, is_active, in_stock)"
        " VALUES($1,$2,'Синтет-булка',10000,TRUE,TRUE) RETURNING id",
        int(persona_id), int(owner))


def test_nastroika_dohodit_do_bazy_i_chitaetsya_obratno():
    async def body():
        from services import evening_sale as es
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await es.set_rule(pool, pid, _ME, enabled=True, from_hour=21)
            saved = await es.rule_of(pool, pid)
            assert saved["enabled"] is True and saved["from_hour"] == 21
            await es.set_rule(pool, pid, _ME, enabled=False, from_hour=21)
            assert (await es.rule_of(pool, pid))["enabled"] is False
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chas_uderzhivaetsya_v_granicah():
    async def body():
        from services import evening_sale as es
        pool = await _pool()
        try:
            pid = await _persona(pool, _ME)
            await es.set_rule(pool, pid, _ME, enabled=True, from_hour=99)
            assert (await es.rule_of(pool, pid))["from_hour"] == es.LAST_HOUR
            await es.set_rule(pool, pid, _ME, enabled=True, from_hour=-5)
            assert (await es.rule_of(pool, pid))["from_hour"] == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_bez_potolka_magazin_v_obhod_ne_popadaet():
    async def body():
        from services import evening_sale as es
        pool = await _pool()
        try:
            zero = await _persona(pool, _ME, cap=0)
            good = await _persona(pool, _ME, cap=15)
            await es.set_rule(pool, zero, _ME, enabled=True, from_hour=0)
            await es.set_rule(pool, good, _ME, enabled=True, from_hour=0)
            ids = {int(r["persona_id"]) for r in await es.active_shops(pool, 23)}
            assert good in ids
            assert zero not in ids, "без потолка скидки распродажи нет вовсе"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_schetchik_vidit_tolko_svoi_magazin():
    async def body():
        from services import evening_sale as es
        pool = await _pool()
        try:
            mine = await _persona(pool, _ME)
            alien = await _persona(pool, _OTHER)
            my_product = await _product(pool, mine, _ME)
            alien_product = await _product(pool, alien, _OTHER)
            for prod, buyer in ((my_product, 5001), (my_product, 5002),
                                (alien_product, 5003)):
                await pool.execute(
                    "INSERT INTO evening_sale_offers(product_id, buyer_chat_id,"
                    " percent) VALUES($1,$2,10)", prod, buyer)
            st = await es.stats(pool, mine, _ME)
            assert st["offers"] == 2 and st["people"] == 2
            assert st["today"] == 2 and st["best_percent"] == 10
            # Чужой магазин своему владельцу виден, моему — нет.
            assert (await es.stats(pool, alien, _ME))["offers"] == 0
            assert (await es.stats(pool, alien, _OTHER))["offers"] == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
