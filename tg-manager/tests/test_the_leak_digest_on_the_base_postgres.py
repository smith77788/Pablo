"""Сводка по чужим контактам на НАСТОЯЩЕМ Postgres.

`digest` читает журнал с интервалом и разбирает JSON детали. Что находка
действительно ложится в журнал, что старое в сводку не попадает и что чужой
владелец её не видит — видно только на живых строках.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_996_501
_OTHER = 990_996_502
_ACTOR = 52_001


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM activity_log WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])


def test_находка_ложится_в_журнал_и_видна_в_сводке():
    from services import leak_guard as lg

    async def body():
        pool = await _pool()
        try:
            found = await lg.scan(
                pool, owner_id=_ME, actor_id=_ACTOR, client="380671112233",
                text="Наберите меня напрямую: +380509998877")
            assert found, "телефон в ответе обязан находиться"
            rows = await lg.digest(pool, _ME)
            assert len(rows) == 1
            assert rows[0]["actor"] == _ACTOR
            assert rows[0]["pushy"] is True
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_старое_в_сводку_не_попадает():
    from services import leak_guard as lg

    async def body():
        pool = await _pool()
        try:
            await lg.scan(pool, owner_id=_ME, actor_id=_ACTOR,
                          client="380671112233",
                          text="мой номер +380509998877")
            await pool.execute(
                "UPDATE activity_log SET occurred_at = NOW()"
                " - make_interval(days => $2) WHERE owner_id=$1",
                _ME, int(lg.DAYS) + 2)
            assert await lg.digest(pool, _ME) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужая_сводка_не_видна_и_чистый_ответ_не_пишется():
    from services import leak_guard as lg

    async def body():
        pool = await _pool()
        try:
            await lg.scan(pool, owner_id=_OTHER, actor_id=_ACTOR,
                          client="380671112233",
                          text="звоните +380509998877")
            assert await lg.digest(pool, _ME) == []
            assert len(await lg.digest(pool, _OTHER)) == 1
            # Обычный ответ без контактов не оставляет следа вовсе.
            assert await lg.scan(pool, owner_id=_ME, actor_id=_ACTOR,
                                 client="380671112233",
                                 text="Да, есть в наличии, 320 грн") == []
            assert await lg.digest(pool, _ME) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
