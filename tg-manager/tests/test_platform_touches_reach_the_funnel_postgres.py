"""Касания с меткой доходят до воронки — на НАСТОЯЩЕМ Postgres.

Заглушка пула не покажет ни ошибку связывания времени ($1::timestamptz минус
интервал), ни то, что record() пишет в таблицу schema_v791. Здесь: касание
записано, оплата из payments засчитана ему, касание вне периода не считается
пришедшим в этот период.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py (нужен
INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import datetime
import os

import pytest

from services import platform_acquisition as pacq

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN"
)

_USER = 999_791_001
_OTHER = 999_791_002
_REF = "test-platform-touch-791"


def test_touch_is_recorded_and_payment_is_attributed():
    import asyncpg

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM platform_touches WHERE user_id = ANY($1)",
                               [_USER, _OTHER])
            await pool.execute("DELETE FROM payments WHERE reference=$1", _REF)
            since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5)
            assert await pacq.record(pool, _USER, pacq.KIND_START, "p77")
            assert await pacq.record(pool, _USER, pacq.KIND_CHECKOUT, "d88")
            assert not await pacq.record(pool, _USER, "bogus", "d88")
            # Касание давностью 10 дней: в окне атрибуции, но не «пришёл за период».
            await pool.execute(
                "INSERT INTO platform_touches(user_id, kind, source, created_at) "
                "VALUES($1,'start','p99', now() - interval '10 days')", _OTHER)
            await pool.execute(
                """INSERT INTO payments(user_id, plan, period_months, currency, amount_crypto,
                       amount_usd, wallet_address, status, reference, confirmed_at, tier)
                   VALUES($1,'paid',1,'USDT_TRC20',29,29,'w','confirmed',$2, now(), 'pro')""",
                _USER, _REF)
            out = await pacq.funnel(pool, since)
        finally:
            await pool.execute("DELETE FROM platform_touches WHERE user_id = ANY($1)",
                               [_USER, _OTHER])
            await pool.execute("DELETE FROM payments WHERE reference=$1", _REF)
            await pool.close()
        return out

    out = asyncio.run(_go())
    rows = {r["source"]: r for r in out["rows"]}
    assert rows["d88"]["checkout"] == 1 and rows["d88"]["paid"] == 1
    assert rows["d88"]["revenue_usd"] == 29
    assert rows["p77"]["started"] == 1
    assert rows.get("p99", {}).get("started", 0) == 0
