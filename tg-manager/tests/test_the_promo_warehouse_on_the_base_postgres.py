"""Склад ботов — на НАСТОЯЩЕМ Postgres.

База отвечает на главное: обновление статусов берёт только созревших и
только своих, занятый заказом бот виден запросом, а удаление чужого бота
ничего не трогает.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_559_101
_OTHER = 990_559_102


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM promo_orders WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM bot_warehouse WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])


async def _bot(pool, owner, name, *, ready_in_days: float, status="aging"):
    now = datetime.now(tz=timezone.utc)
    return await pool.fetchval(
        "INSERT INTO bot_warehouse(owner_id, bot_username, status, registered_at, "
        "ready_at) VALUES($1,$2,$3,$4,$5) RETURNING id",
        owner, name, status, now, now + timedelta(days=ready_in_days))


def test_созревшие_переходят_в_готов_а_остальные_ждут():
    from database.repos import warehouse as wh

    async def body():
        pool = await _pool()
        try:
            ripe = await _bot(pool, _ME, "ripe_bot", ready_in_days=-1)
            green = await _bot(pool, _ME, "green_bot", ready_in_days=5)
            n = await wh.refresh_owner(pool, _ME)
            assert n == 1
            assert await pool.fetchval(
                "SELECT status FROM bot_warehouse WHERE id=$1", ripe) == "ready"
            assert await pool.fetchval(
                "SELECT status FROM bot_warehouse WHERE id=$1", green) == "aging"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужой_склад_не_обновляется():
    from database.repos import warehouse as wh

    async def body():
        pool = await _pool()
        try:
            theirs = await _bot(pool, _OTHER, "their_bot", ready_in_days=-1)
            assert await wh.refresh_owner(pool, _ME) == 0
            assert await pool.fetchval(
                "SELECT status FROM bot_warehouse WHERE id=$1", theirs) == "aging"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_занятый_заказом_бот_виден_запросом():
    async def body():
        pool = await _pool()
        try:
            bot = await _bot(pool, _ME, "busy_bot", ready_in_days=-1, status="ready")
            await pool.execute(
                "INSERT INTO promo_orders(owner_id, keyword, status, bot_id) "
                "VALUES($1,'ключ','waiting',$2)", _ME, bot)
            busy = await pool.fetchval(
                "SELECT COUNT(*) FROM promo_orders WHERE owner_id=$1 AND bot_id=$2 "
                "AND COALESCE(status,'waiting') NOT IN ('cancelled','transferred')",
                _ME, bot)
            assert busy == 1
            await pool.execute(
                "UPDATE promo_orders SET status='cancelled' WHERE bot_id=$1", bot)
            free = await pool.fetchval(
                "SELECT COUNT(*) FROM promo_orders WHERE owner_id=$1 AND bot_id=$2 "
                "AND COALESCE(status,'waiting') NOT IN ('cancelled','transferred')",
                _ME, bot)
            assert free == 0, "отменённый заказ бота больше не держит"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужого_бота_со_склада_не_удалить():
    async def body():
        pool = await _pool()
        try:
            theirs = await _bot(pool, _OTHER, "their_bot2", ready_in_days=-1)
            gone = await pool.fetchval(
                "DELETE FROM bot_warehouse WHERE id=$1 AND owner_id=$2 RETURNING id",
                theirs, _ME)
            assert gone is None
            assert await pool.fetchval(
                "SELECT COUNT(*) FROM bot_warehouse WHERE id=$1", theirs) == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
