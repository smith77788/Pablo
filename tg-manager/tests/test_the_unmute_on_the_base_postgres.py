"""Возврат подсказок на НАСТОЯЩЕМ Postgres: вернулась одна, остальные молчат.

`unmute` переписывает сразу два состояния организма («snoozed» и
«dismissed»). Что возврат одной подсказки не задевает другие и что «вернуть
все» действительно очищает оба списка, видно только на живых строках.
"""
from __future__ import annotations

import asyncio
import os
import time

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_996_801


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


def test_возврат_одной_не_трогает_остальные():
    from services.organism import brain, spine

    async def body():
        pool = await _pool()
        try:
            await brain.snooze(pool, _ME, "vault_down", "24h")
            await brain.snooze(pool, _ME, "ban_risk", "7d")
            await spine.state_set(pool, _ME, "dismissed", ["ops_stuck"])
            assert await brain.unmute(pool, _ME, "vault_down") == 1
            left = await spine.state_get(pool, _ME, brain.SNOOZE_KEY, {}) or {}
            assert "vault_down" not in left
            assert "ban_risk" in left
            assert await spine.state_get(pool, _ME, "dismissed", []) == ["ops_stuck"]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_вернуть_все_очищает_оба_списка():
    from services.organism import brain, spine

    async def body():
        pool = await _pool()
        try:
            await brain.snooze(pool, _ME, "vault_down", "6h")
            await spine.state_set(pool, _ME, "dismissed", ["ops_stuck", "graph_cold"])
            assert await brain.unmute(pool, _ME) == 3
            assert await spine.state_get(pool, _ME, brain.SNOOZE_KEY, {}) == {}
            assert await spine.state_get(pool, _ME, "dismissed", []) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_возвращать_нечего_это_ноль_а_не_успех():
    from services.organism import brain, spine

    async def body():
        pool = await _pool()
        try:
            assert await brain.unmute(pool, _ME) == 0
            assert await brain.unmute(pool, _ME, "vault_down") == 0
            # Истёкшая глушилка возвратом не считается: она и так не молчит.
            await spine.state_set(pool, _ME, brain.SNOOZE_KEY,
                                  {"old_one": time.time() - 10})
            assert await brain.unmute(pool, _ME, "old_one") == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
