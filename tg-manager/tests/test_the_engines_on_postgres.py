"""Моторы на НАСТОЯЩЕМ Postgres: живой и молчащий различаются. СИНТЕТИКА."""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_PREFIX = "sintet-motor"


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    await pool.execute(
        "DELETE FROM process_heartbeats WHERE worker_id LIKE $1", _PREFIX + "%")


async def _beat(pool, name, role, *, seconds_ago=0):
    await pool.execute(
        "INSERT INTO process_heartbeats(worker_id, role, started_at, last_seen)"
        " VALUES($1,$2, now() - make_interval(secs => $3),"
        "        now() - make_interval(secs => $3))",
        f"{_PREFIX}:{name}", role, int(seconds_ago))


def test_zhivoy_i_molchashchiy_razlichayutsya():
    async def body():
        import asyncpg
        from services import replica_guard as rg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            await _beat(pool, "1:aaaa", "worker", seconds_ago=5)
            await _beat(pool, "2:bbbb", "worker", seconds_ago=3600)
            d = await rg.processes(pool)
            mine = {r["worker"]: r for r in d["rows"]}
            assert mine["1:aaaa"]["alive"] is True, d
            assert mine["2:bbbb"]["alive"] is False, d
            assert mine["2:bbbb"]["age_s"] >= 3500
            assert d["alive"] >= 1 and d["silent"] >= 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_vcherashnie_processy_v_spisok_ne_popadayut():
    async def body():
        import asyncpg
        from services import replica_guard as rg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            await _beat(pool, "3:cccc", "worker", seconds_ago=90_000)
            names = [r["worker"] for r in (await rg.processes(pool))["rows"]]
            assert "3:cccc" not in names, names
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_ispolniteli_schitayutsya_otdelno_ot_prochih():
    async def body():
        import asyncpg
        from services import replica_guard as rg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            await _beat(pool, "4:dddd", "bot", seconds_ago=2)
            before = await rg.processes(pool)
            await _beat(pool, "5:eeee", "worker", seconds_ago=2)
            after = await rg.processes(pool)
            assert after["alive_executors"] == before["alive_executors"] + 1, (
                before, after)
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
