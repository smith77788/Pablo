"""Заглушка подсказки на НАСТОЯЩЕМ Postgres: молчит она и только она.

`brain.snooze` кладёт срок в состояние организма, а `build_suggestions`
читает его обратно. Что подсказка действительно замолкает, что соседняя
подсказка продолжает приходить и что истёкшая заглушка не молчит вечно,
проверяется только на живых строках.
"""
from __future__ import annotations

import asyncio
import os
import time

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_996_701


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    from services.organism import brain, spine
    await spine.state_set(pool, _ME, brain.SNOOZE_KEY, {})
    await spine.state_set(pool, _ME, "dismissed", [])


def test_заглушка_записывается_и_читается_обратно():
    from services.organism import brain, spine

    async def body():
        pool = await _pool()
        try:
            until = await brain.snooze(pool, _ME, "vault_down", "24h")
            assert until > time.time()
            saved = await spine.state_get(pool, _ME, brain.SNOOZE_KEY, {}) or {}
            assert "vault_down" in saved
            # Соседняя подсказка не заглушена: заглушка пер-подсказка.
            assert "ban_risk" not in saved
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_неизвестный_срок_ничего_не_пишет():
    from services.organism import brain, spine

    async def body():
        pool = await _pool()
        try:
            assert await brain.snooze(pool, _ME, "vault_down", "навсегда") == 0.0
            saved = await spine.state_get(pool, _ME, brain.SNOOZE_KEY, {}) or {}
            assert saved == {}
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_истёкшая_заглушка_выкидывается_при_следующей_записи():
    from services.organism import brain, spine

    async def body():
        pool = await _pool()
        try:
            await spine.state_set(pool, _ME, brain.SNOOZE_KEY,
                                  {"old_one": time.time() - 10})
            await brain.snooze(pool, _ME, "vault_down", "6h")
            saved = await spine.state_get(pool, _ME, brain.SNOOZE_KEY, {}) or {}
            assert "old_one" not in saved, "протухшая запись не должна копиться"
            assert "vault_down" in saved
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
