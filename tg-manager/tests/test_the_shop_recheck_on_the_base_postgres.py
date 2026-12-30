"""Проверка канала магазина на НАСТОЯЩЕМ Postgres: подтверждение и отказ.

`recheck` пишет в БД (`sales_shops.channel_ok`, товары продавца), и только
живая база показывает, что отметка действительно легла и перечиталась.
Чтение канала подменяется: в тестах наружу не ходим.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_992_801
_BOT = 7_992_801


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM sales_shops WHERE persona_id IN "
        "(SELECT id FROM bot_sales_personas WHERE owner_id=$1)", _ME)
    await pool.execute(
        "DELETE FROM bot_sales_products WHERE persona_id IN "
        "(SELECT id FROM bot_sales_personas WHERE owner_id=$1)", _ME)
    await pool.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", _ME)
    await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", _ME)


async def _shop(pool, *, channel="synthetic_channel"):
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, first_name, "
        "is_active) VALUES($1,$2,'synthetic-not-a-token','synthetic_shop',"
        "'Синтетический магазин',TRUE) ON CONFLICT (bot_id) DO NOTHING", _BOT, _ME)
    pid = await pool.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name) "
        "VALUES($1,$2,'Синтетический продавец') RETURNING id", _ME, _BOT)
    await pool.execute(
        "INSERT INTO sales_shops(persona_id, token, title, channel, channel_ok) "
        "VALUES($1,'synthetictoken0001','Витрина',$2,FALSE)", pid, channel)
    from services import sales_shop
    return await sales_shop.of_persona(pool, pid)


def test_ссылка_в_канале_подтверждает_канал(monkeypatch):
    from services import sales_catalog, sales_shop

    async def body():
        pool = await _pool()
        try:
            shop = await _shop(pool)

            async def fake_read(channel, *, pages=1):
                assert channel == "synthetic_channel"
                return {"title": "Канал", "about": "", "goods": [],
                        "raw": f"текст поста со ссылкой {sales_shop.START}"
                               f"{shop['token']} внутри", "text": ""}

            monkeypatch.setattr(sales_catalog, "read_channel", fake_read)
            done = await sales_shop.recheck(pool, shop)
            assert done["verified"] is True
            assert done["channel_ok"] is True
            assert await pool.fetchval(
                "SELECT channel_ok FROM sales_shops WHERE persona_id=$1",
                shop["persona_id"]) is True
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_канал_без_ссылки_остаётся_неподтверждённым(monkeypatch):
    from services import sales_catalog, sales_shop

    async def body():
        pool = await _pool()
        try:
            shop = await _shop(pool)

            async def fake_read(channel, *, pages=1):
                return {"title": "Канал", "about": "", "goods": [],
                        "raw": "обычный пост без ссылки", "text": ""}

            monkeypatch.setattr(sales_catalog, "read_channel", fake_read)
            done = await sales_shop.recheck(pool, shop)
            assert not done.get("verified")
            assert done["channel_ok"] is False, (
                "«не подтверждён» — честный ответ, а не ошибка")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_магазин_без_канала_отказывает_причиной():
    from services import sales_shop, sales_source

    async def body():
        pool = await _pool()
        try:
            shop = await _shop(pool, channel="")
            with pytest.raises(sales_source.SourceError) as e:
                await sales_shop.recheck(pool, shop)
            assert "канал" in str(e.value).lower()
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
