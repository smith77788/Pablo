"""Остаток квоты на НАСТОЯЩЕМ Postgres: списание и показ считают одно и то же.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 4, 8 и 9 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_701


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_spisanie_umenshaet_imenno_tot_ostatok_chto_pokazhem(monkeypatch):
    import asyncpg

    monkeypatch.setenv("QUOTA_FREE_OPS_MONTH", "3")
    from services import free_quota as q

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM free_op_usage WHERE owner_id=$1", _ME)
            before = await q.remaining(pool, _ME)
            took = [await q.consume(pool, _ME, "bulk_join") for _ in range(4)]
            after = await q.remaining(pool, _ME)
            # Прогрев квоту не тратит — иначе план встал бы на второй день.
            warm = await q.consume(pool, _ME, "account_warmup")
            after_warm = await q.remaining(pool, _ME)
            await q.refund(pool, _ME)
            after_refund = await q.remaining(pool, _ME)
            await pool.execute("DELETE FROM free_op_usage WHERE owner_id=$1", _ME)
            return before, took, after, warm, after_warm, after_refund
        finally:
            await pool.close()

    before, took, after, warm, after_warm, after_refund = _run(go())
    assert before == 3 and took == [True, True, True, False], took
    assert after == 0 and q.words(after).startswith("бесплатные 3 операций")
    assert warm is False and after_warm == 0, "прогрев не списывает квоту"
    assert after_refund == 1, "возврат единицы виден в том же остатке"
