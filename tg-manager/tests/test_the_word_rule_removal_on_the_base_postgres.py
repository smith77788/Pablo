"""Убрать одно правило — на НАСТОЯЩЕМ Postgres: остальные остаются.

Правила лежат одной строкой настроек (`platform_settings`), поэтому удаление
одного — это перезапись всего списка. Именно здесь легко потерять соседние,
и проверить это можно только на живой базе.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_993_901
_OTHER = 990_993_902


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    from services import word_rules as wr
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute(
        "DELETE FROM platform_settings WHERE key = ANY($1::text[])",
        [wr.SETTING % _ME, wr.SETTING % _OTHER])
    return pool


def test_убирается_ровно_одно_правило():
    from services import word_rules as wr

    async def body():
        pool = await _pool()
        try:
            await wr.save(pool, _ME, [
                {"raw": "первое", "user_id": 1},
                {"raw": "второе", "user_id": 2},
                {"raw": "третье", "user_id": 3},
            ])
            gone = await wr.remove(pool, _ME, 1)
            assert gone and gone["raw"] == "второе"
            left = [r["raw"] for r in await wr.load(pool, _ME)]
            assert left == ["первое", "третье"], "соседние правила обязаны уцелеть"
        finally:
            await pool.execute(
                "DELETE FROM platform_settings WHERE key=$1", wr.SETTING % _ME)
            await pool.close()

    _run(body())


def test_номер_вне_списка_ничего_не_трогает():
    from services import word_rules as wr

    async def body():
        pool = await _pool()
        try:
            await wr.save(pool, _ME, [{"raw": "единственное", "user_id": 1}])
            assert await wr.remove(pool, _ME, 5) is None
            assert await wr.remove(pool, _ME, -1) is None
            assert len(await wr.load(pool, _ME)) == 1
        finally:
            await pool.execute(
                "DELETE FROM platform_settings WHERE key=$1", wr.SETTING % _ME)
            await pool.close()

    _run(body())


def test_чужие_правила_не_трогаются():
    from services import word_rules as wr

    async def body():
        pool = await _pool()
        try:
            await wr.save(pool, _ME, [{"raw": "моё", "user_id": 1}])
            await wr.save(pool, _OTHER, [{"raw": "чужое", "user_id": 2}])
            await wr.remove(pool, _ME, 0)
            assert await wr.load(pool, _ME) == []
            alien = [r["raw"] for r in await wr.load(pool, _OTHER)]
            assert alien == ["чужое"]
        finally:
            await pool.execute(
                "DELETE FROM platform_settings WHERE key = ANY($1::text[])",
                [wr.SETTING % _ME, wr.SETTING % _OTHER])
            await pool.close()

    _run(body())
