"""Полка на НАСТОЯЩЕМ Postgres: без цены товар не продаётся.

`add_drafts`/`waiting`/`apply_prices` — это SQL с условиями по
`attributes->>'shelf'` и `NOT is_active`. Заглушка подтвердит любой ответ;
что позиция заводится выключенной, что цену получает только позиция с полки
и что чужой товар голосом не включится, видно лишь на живых строках.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_996_601
_BOT = 7_996_601


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", _ME)
    await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _ME)
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", _ME)


async def _persona(pool):
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name,"
        " is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_shelf',"
        "'Синтетический бот',TRUE) ON CONFLICT (bot_id) DO NOTHING", _BOT, _ME)
    return await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name) "
        "VALUES($1,$2,'Синтетический продавец') RETURNING id", _ME, _BOT)


def test_позиции_с_полки_заводятся_выключенными_и_без_цены():
    from services import shelf_catalog as sc

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool)
            added = await sc.add_drafts(pool, pid, _ME, ["Медовик", "Эклеры"])
            assert len(added) == 2
            rows = await pool.fetch(
                "SELECT name, price_cents, is_active FROM bot_sales_products"
                " WHERE persona_id=$1 ORDER BY name", pid)
            assert [int(r["price_cents"]) for r in rows] == [0, 0]
            assert not any(r["is_active"] for r in rows)
            waiting = await sc.waiting(pool, pid)
            assert {w["name"] for w in waiting} == {"Медовик", "Эклеры"}
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_цена_включает_позицию_и_убирает_её_из_очереди():
    from services import shelf_catalog as sc

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool)
            await sc.add_drafts(pool, pid, _ME, ["Медовик", "Эклеры"])
            done = await sc.apply_prices(pool, pid, {"Медовик": 150_000})
            assert done == 1
            row = await pool.fetchrow(
                "SELECT price_cents, is_active, attributes FROM bot_sales_products"
                " WHERE persona_id=$1 AND name='Медовик'", pid)
            assert int(row["price_cents"]) == 150_000
            assert row["is_active"] is True
            assert [w["name"] for w in await sc.waiting(pool, pid)] == ["Эклеры"]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_товар_выключенный_владельцем_так_не_включается():
    from services import shelf_catalog as sc

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool)
            # Обычный товар владельца: без пометки полки и выключен им самим.
            await pool.execute(
                "INSERT INTO bot_sales_products(persona_id, owner_id, name,"
                " price_cents, in_stock, is_active)"
                " VALUES($1,$2,'Старый торт',0,TRUE,FALSE)", pid, _ME)
            assert await sc.apply_prices(pool, pid, {"Старый торт": 50_000}) == 0
            row = await pool.fetchrow(
                "SELECT price_cents, is_active FROM bot_sales_products"
                " WHERE persona_id=$1 AND name='Старый торт'", pid)
            assert int(row["price_cents"]) == 0
            assert row["is_active"] is False
            assert await sc.waiting(pool, pid) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_повторное_фото_не_плодит_дубли():
    from services import shelf_catalog as sc

    async def body():
        pool = await _pool()
        try:
            pid = await _persona(pool)
            await sc.add_drafts(pool, pid, _ME, ["Медовик"])
            again = await sc.add_drafts(pool, pid, _ME, ["медовик", "Эклеры"])
            assert [a["name"] for a in again] == ["Эклеры"]
            count = await pool.fetchval(
                "SELECT count(*) FROM bot_sales_products WHERE persona_id=$1", pid)
            assert int(count) == 2
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
