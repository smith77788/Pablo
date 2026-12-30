"""Переключатель утреннего плана на НАСТОЯЩЕМ Postgres.

Состояние плана лежит в своей таблице (`crm_morning_plans`), а экран читает
его одним запросом вместе с остальными переключателями. Что чтение видит
именно запись этого владельца и что выключение действительно сохраняется,
проверяется только на живых строках.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_997_101
_OTHER = 990_997_102


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM crm_morning_plans WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])


def test_по_умолчанию_план_присылается():
    from services.mini_app_crm_tools import _toggles

    async def body():
        pool = await _pool()
        try:
            assert (await _toggles(pool, _ME))["plan"] is True
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_выключение_сохраняется_и_читается_обратно():
    from services import crm_morning_plan as mp
    from services.mini_app_crm_tools import _toggles

    async def body():
        pool = await _pool()
        try:
            await mp.set_enabled(pool, _ME, False)
            assert (await _toggles(pool, _ME))["plan"] is False
            await mp.set_enabled(pool, _ME, True)
            assert (await _toggles(pool, _ME))["plan"] is True
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_настройка_не_влияет():
    from services import crm_morning_plan as mp
    from services.mini_app_crm_tools import _toggles

    async def body():
        pool = await _pool()
        try:
            await mp.set_enabled(pool, _OTHER, False)
            assert (await _toggles(pool, _ME))["plan"] is True
            assert (await _toggles(pool, _OTHER))["plan"] is False
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
