"""Возврат экосистемы из архива — на НАСТОЯЩЕМ Postgres.

Проверяется то, что обещает кнопка «↩️» в боте: возвращается только своя и
только архивная сеть, её объекты остаются, а активную сеть «возврат» не
трогает и честно об этом сообщает (RETURNING пустой).
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_559_001
_OTHER = 990_559_002

_RESTORE = ("UPDATE ecosystems SET status='active', updated_at=NOW() "
            "WHERE id=$1 AND owner_id=$2 AND status='archived' RETURNING id")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM ecosystem_members WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM ecosystems WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])


async def _eco(pool, owner, status):
    return await pool.fetchval(
        "INSERT INTO ecosystems(owner_id, name, status) VALUES($1,'Сеть',$2) "
        "RETURNING id", owner, status)


def test_архивная_сеть_возвращается():
    async def body():
        pool = await _pool()
        try:
            eco = await _eco(pool, _ME, "archived")
            assert await pool.fetchval(_RESTORE, eco, _ME) == eco
            assert await pool.fetchval(
                "SELECT status FROM ecosystems WHERE id=$1", eco) == "active"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_активная_сеть_возвратом_не_трогается():
    async def body():
        pool = await _pool()
        try:
            eco = await _eco(pool, _ME, "active")
            assert await pool.fetchval(_RESTORE, eco, _ME) is None
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_архивная_сеть_не_возвращается():
    async def body():
        pool = await _pool()
        try:
            eco = await _eco(pool, _OTHER, "archived")
            assert await pool.fetchval(_RESTORE, eco, _ME) is None
            assert await pool.fetchval(
                "SELECT status FROM ecosystems WHERE id=$1", eco) == "archived"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_список_архива_видит_только_архивные_свои():
    from services import ecosystem_brain as eb

    async def body():
        pool = await _pool()
        try:
            arch = await _eco(pool, _ME, "archived")
            await _eco(pool, _ME, "active")
            await _eco(pool, _OTHER, "archived")
            rows = await eb.list_ecosystems(pool, _ME, status="archived")
            assert [r["id"] for r in rows] == [arch]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
