"""Удаление плана прогрева и конкурента на НАСТОЯЩЕМ Postgres.

Без `RETURNING` обе ручки отвечали «ok» и на чужую строку, и на уже
удалённую: владелец видел «✅ Удалено», список перезагружался, запись стояла
на месте. Проверяется ровно тот SQL, которым теперь отвечает ручка.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_884_601
_OTHER = 990_884_602


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    for t in ("account_warmup_plans", "competitors"):
        await pool.execute(
            f"DELETE FROM {t} WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])


def test_план_прогрева_удаляется_один_раз():
    async def body():
        pool = await _pool()
        try:
            pid = await pool.fetchval(
                "INSERT INTO account_warmup_plans(owner_id, account_id) "
                "VALUES($1, $2) RETURNING id", _ME, 998_884_601)
            first = await pool.fetchval(
                "DELETE FROM account_warmup_plans WHERE id=$1 AND owner_id=$2 "
                "RETURNING id", pid, _ME)
            assert first == pid
            second = await pool.fetchval(
                "DELETE FROM account_warmup_plans WHERE id=$1 AND owner_id=$2 "
                "RETURNING id", pid, _ME)
            assert second is None, "второй раз удалять нечего — это 404"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужой_план_прогрева_не_удаляется():
    async def body():
        pool = await _pool()
        try:
            pid = await pool.fetchval(
                "INSERT INTO account_warmup_plans(owner_id, account_id) "
                "VALUES($1, $2) RETURNING id", _OTHER, 998_884_602)
            got = await pool.fetchval(
                "DELETE FROM account_warmup_plans WHERE id=$1 AND owner_id=$2 "
                "RETURNING id", pid, _ME)
            assert got is None
            left = await pool.fetchval(
                "SELECT COUNT(*) FROM account_warmup_plans WHERE id=$1", pid)
            assert int(left) == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_конкурент_удаляется_один_раз_и_только_свой():
    async def body():
        pool = await _pool()
        try:
            mine = await pool.fetchval(
                "INSERT INTO competitors(owner_id, username) "
                "VALUES($1,'synthetic_rival') RETURNING id", _ME)
            alien = await pool.fetchval(
                "INSERT INTO competitors(owner_id, username) "
                "VALUES($1,'alien_rival') RETURNING id", _OTHER)
            assert await pool.fetchval(
                "DELETE FROM competitors WHERE id=$1 AND owner_id=$2 RETURNING id",
                mine, _ME) == mine
            assert await pool.fetchval(
                "DELETE FROM competitors WHERE id=$1 AND owner_id=$2 RETURNING id",
                mine, _ME) is None
            assert await pool.fetchval(
                "DELETE FROM competitors WHERE id=$1 AND owner_id=$2 RETURNING id",
                alien, _ME) is None
            assert int(await pool.fetchval(
                "SELECT COUNT(*) FROM competitors WHERE id=$1", alien)) == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
