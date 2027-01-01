"""Лимит рекламы на НАСТОЯЩЕМ Postgres: резерв, отказ сверх лимита, возврат.

КАК ЗАПУСТИТЬ — см. tests/test_invite_e2e_postgres.py (нужен INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN"
)


def test_reserve_stops_at_the_cap(monkeypatch):
    import asyncpg

    from services import ad_budget as ab
    monkeypatch.setenv(ab.ENV, "50")

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        try:
            await pool.execute("DELETE FROM platform_ad_spend WHERE channel='test'")
            a = await ab.reserve(pool, "test", 30)
            b = await ab.reserve(pool, "test", 25)          # 55 > 50 — отказ
            await ab.release(pool, a)
            c = await ab.reserve(pool, "test", 25)          # резерв вернули — влезает
            await ab.confirm(pool, c)
            spent = await ab.used(pool)
        finally:
            await pool.execute("DELETE FROM platform_ad_spend WHERE channel='test'")
            await pool.close()
        return a, b, c, spent

    a, b, c, spent = asyncio.run(_go())
    assert a and b is None and c
    assert spent >= 25
