"""Выборка referral_offer на НАСТОЯЩЕМ Postgres: таблица повтора и окно первого результата.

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

_FRESH, _SENT, _OLD = 999_794_001, 999_794_002, 999_794_003


def test_due_skips_already_offered_and_too_old():
    import asyncpg

    from services import referral_offer as ro

    async def _go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        ids = [_FRESH, _SENT, _OLD]
        try:
            await pool.execute("DELETE FROM onboarding_progress WHERE owner_id = ANY($1)", ids)
            await pool.execute("DELETE FROM notification_dedup WHERE user_id = ANY($1)", ids)
            for uid, ago in ((_FRESH, "2 days"), (_SENT, "2 days"), (_OLD, "30 days")):
                await pool.execute(
                    "INSERT INTO onboarding_progress(owner_id, activated_at) "
                    f"VALUES($1, now() - interval '{ago}')", uid)
            await pool.execute(
                "INSERT INTO notification_dedup(user_id, dedup_key, last_sent) VALUES($1,$2,now())",
                _SENT, ro.DEDUP_KEY)
            due = await ro._due(pool)
        finally:
            await pool.execute("DELETE FROM onboarding_progress WHERE owner_id = ANY($1)", ids)
            await pool.execute("DELETE FROM notification_dedup WHERE user_id = ANY($1)", ids)
            await pool.close()
        return due

    due = asyncio.run(_go())
    assert _FRESH in due and _SENT not in due and _OLD not in due
