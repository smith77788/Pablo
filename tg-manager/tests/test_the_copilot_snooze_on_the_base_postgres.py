"""Снуз аналитика — на НАСТОЯЩЕМ Postgres.

Память процесса переживёт ровно до перезапуска. Проверяем то, ради чего
снуз вообще пишется в базу: запись есть, её читает `reload_snoozes_from_db`
после «перезапуска» (очистки памяти), а снятие снуза снимает его и после
перечитывания.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_558_701


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    from services import infra_copilot as ic
    ic._snooze_until.pop(_ME, None)
    await pool.execute(
        "DELETE FROM platform_settings WHERE key=$1", f"copilot_snooze_{_ME}")


def test_снуз_доживает_до_перезапуска():
    from services import infra_copilot as ic

    async def body():
        pool = await _pool()
        try:
            await ic.snooze(pool, _ME, 6)
            assert ic.is_snoozed(_ME) is True
            saved = await pool.fetchval(
                "SELECT value FROM platform_settings WHERE key=$1",
                f"copilot_snooze_{_ME}")
            assert saved and float(saved) > 0
            # «Перезапуск»: память пуста, состояние читается из базы.
            ic._snooze_until.pop(_ME, None)
            assert ic.is_snoozed(_ME) is False
            await ic.reload_snoozes_from_db(pool)
            assert ic.is_snoozed(_ME) is True
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_снятие_снуза_переживает_перезапуск():
    from services import infra_copilot as ic

    async def body():
        pool = await _pool()
        try:
            await ic.snooze(pool, _ME, 6)
            await ic.unsnooze(pool, _ME)
            assert ic.is_snoozed(_ME) is False
            ic._snooze_until.pop(_ME, None)
            await ic.reload_snoozes_from_db(pool)
            assert ic.is_snoozed(_ME) is False, "снятый снуз не воскресает из базы"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_предел_снуза_не_обойти_большим_числом():
    from services import infra_copilot as ic

    async def body():
        pool = await _pool()
        try:
            exp = await ic.snooze(pool, _ME, 10_000)
            import time
            assert exp - time.time() <= ic.MAX_SNOOZE_HOURS * 3600 + 5
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
