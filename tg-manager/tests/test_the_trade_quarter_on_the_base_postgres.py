"""Квартал на НАСТОЯЩЕМ Postgres: вступление записывается, сосед — это я не я.

`quarter_of`/`join`/`leave` лежат в платформенных настройках, а `members`
читает их все и отбирает по значению. Заглушка подтвердит любой ответ: что
владелец действительно оказался в квартале и что себя соседом не
предлагают, видно только на живых строках.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_996_401
_MATE = 990_996_402
_FAR = 990_996_403
_QUARTER = "Левый берег, шины"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    from services import trade_quarter as tq
    for owner in (_ME, _MATE, _FAR):
        await pool.execute("DELETE FROM platform_settings WHERE key=$1",
                           tq.SETTING % owner)


def test_вступление_и_выход_действительно_записываются():
    from services import trade_quarter as tq

    async def body():
        pool = await _pool()
        try:
            assert await tq.quarter_of(pool, _ME) == ""
            assert await tq.join(pool, _ME, _QUARTER) == _QUARTER
            assert await tq.quarter_of(pool, _ME) == _QUARTER
            await tq.leave(pool, _ME)
            assert await tq.quarter_of(pool, _ME) == ""
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_себя_соседом_не_предлагаем_а_чужой_квартал_не_считаем():
    from services import trade_quarter as tq

    async def body():
        pool = await _pool()
        try:
            await tq.join(pool, _ME, _QUARTER)
            await tq.join(pool, _MATE, _QUARTER)
            await tq.join(pool, _FAR, "Правый берег, кофе")
            mates = await tq.members(pool, _QUARTER, without=_ME)
            assert _MATE in mates
            assert _ME not in mates
            assert _FAR not in mates
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_без_квартала_соседей_нет_и_поиск_молчит():
    from services import trade_quarter as tq

    async def body():
        pool = await _pool()
        try:
            found = await tq.neighbours_with(pool, _ME, "резина R16")
            assert found == {"quarter": "", "members": 0, "offers": []}
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
