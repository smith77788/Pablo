"""История SEO-проверок — на НАСТОЯЩЕМ Postgres: запись, порядок, чужое.

Заглушка не покажет главного: проверка, сохранённая из мини-аппа, читается
тем же помощником, которым экран бота рисует историю, свежая идёт первой, а
чужая проверка в выборку владельца не попадает.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_557_401, 990_557_402
_ENT = 778_812_301


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute(
        "DELETE FROM seo_score_history WHERE owner_id = ANY($1::bigint[])",
        [_OWNER, _OTHER])
    return pool


def test_проверка_сохраняется_и_читается_обратно():
    from database import db

    async def body():
        pool = await _pool()
        try:
            await db.save_seo_score(pool, owner_id=_OWNER, entity_type="bot",
                                    entity_id=_ENT, score=41, tips=["добавьте ключи"])
            await db.save_seo_score(pool, owner_id=_OWNER, entity_type="bot",
                                    entity_id=_ENT, score=73, tips=["почти готово"])
            rows = await db.get_seo_score_history(pool, _OWNER, "bot", _ENT, limit=10)
            assert [r["score"] for r in rows] == [73, 41], "свежая проверка идёт первой"
            tips = json.loads(rows[0]["tips_json"])
            assert tips == ["почти готово"]
            assert rows[0]["checked_at"] is not None
        finally:
            await pool.close()

    _run(body())


def test_чужая_проверка_в_выборку_не_попадает():
    from database import db

    async def body():
        pool = await _pool()
        try:
            await db.save_seo_score(pool, owner_id=_OTHER, entity_type="bot",
                                    entity_id=_ENT, score=99, tips=[])
            rows = await db.get_seo_score_history(pool, _OWNER, "bot", _ENT, limit=10)
            assert rows == [] or all(r["score"] != 99 for r in rows)
        finally:
            await pool.close()

    _run(body())


def test_объект_другого_типа_не_смешивается():
    from database import db

    async def body():
        pool = await _pool()
        try:
            await db.save_seo_score(pool, owner_id=_OWNER, entity_type="channel",
                                    entity_id=_ENT, score=55, tips=[])
            bots = await db.get_seo_score_history(pool, _OWNER, "bot", _ENT, limit=10)
            chans = await db.get_seo_score_history(pool, _OWNER, "channel", _ENT, limit=10)
            assert [r["score"] for r in chans] == [55]
            assert all(r["score"] != 55 for r in bots)
        finally:
            await pool.close()

    _run(body())
