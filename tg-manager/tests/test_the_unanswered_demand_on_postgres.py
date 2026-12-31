"""Незакрытый спрос на НАСТОЯЩЕМ Postgres. ДАННЫЕ СИНТЕТИЧЕСКИЕ.

Что спрос общий (он ничей — товара нет ни у кого), а прайс, показ в поиске и
скрытые товары читаются только по владельцу, видно лишь на живых строках:
разъехавшееся условие на заглушке было бы невидимо.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_997_951
_OTHER = 990_997_952
_MARK = "синтет-демо-слово"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    owners = [_ME, _OTHER]
    await pool.execute("DELETE FROM net_demand WHERE $1 = ANY(words)", _MARK)
    await pool.execute(
        "DELETE FROM bot_sales_products WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM bot_sales_personas WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM seller_public WHERE owner_id = ANY($1::bigint[])", owners)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _ask(pool, word, times=1, *, days_ago=1):
    for _ in range(times):
        await pool.execute(
            "INSERT INTO net_demand(words, query_text, source, created_at)"
            " VALUES($1::text[], $2, 'search', now() - make_interval(days => $3))",
            [_MARK, word], word, int(days_ago))


async def _product(pool, owner, name, *, active=True, in_stock=True):
    pid = await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, name, is_active)"
        " VALUES($1,'Синтетик',TRUE) RETURNING id", int(owner))
    await pool.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents,"
        " is_active, in_stock) VALUES($1,$2,$3,10000,$4,$5)",
        int(pid), int(owner), name, bool(active), bool(in_stock))


def test_to_chto_est_v_praise_otmecheno():
    async def body():
        from services import demand_map as dm
        pool = await _pool()
        try:
            await _ask(pool, "синтет-чехол", 3)
            await _ask(pool, "синтет-зарядка", 2)
            await _product(pool, _ME, "Синтет-чехол силиконовый")
            d = await dm.for_owner(pool, _ME, days=7)
            rows = {r["word"]: r for r in d["rows"]}
            assert rows["синтет-чехол"]["have"] is True, d
            assert rows["синтет-зарядка"]["have"] is False, d
            assert rows["синтет-чехол"]["asks"] == 3
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhoi_prais_ne_delaet_slovo_nashim():
    async def body():
        from services import demand_map as dm
        pool = await _pool()
        try:
            await _ask(pool, "синтет-чехол", 2)
            await _product(pool, _OTHER, "Синтет-чехол силиконовый")
            d = await dm.for_owner(pool, _ME, days=7)
            assert d["rows"] and all(not r["have"] for r in d["rows"]), d
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_vyklyuchennye_tovary_poschitany_otdelno():
    async def body():
        from services import demand_map as dm
        pool = await _pool()
        try:
            await _ask(pool, "синтет-чехол", 2)
            await _product(pool, _ME, "Синтет-чехол", in_stock=False)
            d = await dm.for_owner(pool, _ME, days=7)
            assert d["hidden_products"] == 1, d
            assert d["in_search"] is False, "показ в поиске по умолчанию выключен"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_staryi_spros_za_period_ne_popadaet():
    async def body():
        from services import demand_map as dm
        pool = await _pool()
        try:
            await _ask(pool, "синтет-старое", 2, days_ago=40)
            await _ask(pool, "синтет-свежее", 2, days_ago=1)
            words = [r["word"] for r in (await dm.for_owner(pool, _ME, days=7))["rows"]]
            assert "синтет-свежее" in words and "синтет-старое" not in words, words
            wide = [r["word"] for r in (await dm.for_owner(pool, _ME, days=90))["rows"]]
            assert "синтет-старое" in wide, wide
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
