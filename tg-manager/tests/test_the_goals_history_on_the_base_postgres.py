"""История целей — на НАСТОЯЩЕМ Postgres: запись, порядок и чужое.

Ручки истории опираются на db.create_intent / list_intents / get_intent.
Проверяется то, чего заглушка не покажет: jsonb-план доезжает целиком,
список идёт новыми вперёд, чужая цель не открывается.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_557_201, 990_557_202


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute("DELETE FROM intents WHERE owner_id = ANY($1::bigint[])",
                       [_OWNER, _OTHER])
    return pool


def test_план_доезжает_целиком_и_список_идёт_новыми_вперёд():
    from database import db

    async def body():
        pool = await _pool()
        try:
            plan = {"goal": "каналы по столицам", "steps": ["шаг один", "шаг два"],
                    "account_ids": [1, 2, 3]}
            first = await db.create_intent(
                pool, _OWNER, "presence", "хочу каналы", plan, "balanced", {})
            second = await db.create_intent(
                pool, _OWNER, "growth", "хочу подписчиков", {"steps": []},
                "balanced", {})
            rows = await db.list_intents(pool, _OWNER, limit=20)
            assert [r["id"] for r in rows] == [second, first], "порядок не по свежести"
            got = await db.get_intent(pool, first, _OWNER)
            saved = got["plan"]
            if isinstance(saved, str):
                import json
                saved = json.loads(saved)
            assert saved["steps"] == ["шаг один", "шаг два"]
            assert saved["goal"] == "каналы по столицам"
            # Статус по умолчанию — черновик: экран подписывает его словом.
            assert got["status"] == "draft"
        finally:
            await pool.execute("DELETE FROM intents WHERE owner_id = ANY($1::bigint[])",
                               [_OWNER, _OTHER])
            await pool.close()

    _run(body())


def test_чужая_цель_не_открывается_и_в_чужой_список_не_попадает():
    from database import db

    async def body():
        pool = await _pool()
        try:
            mine = await db.create_intent(
                pool, _OWNER, "audit", "проверить флот", {"steps": ["а"]},
                "balanced", {})
            await db.create_intent(
                pool, _OTHER, "audit", "чужая цель", {"steps": ["б"]},
                "balanced", {})
            assert await db.get_intent(pool, mine, _OTHER) is None
            rows = await db.list_intents(pool, _OTHER, limit=20)
            assert mine not in [r["id"] for r in rows]
        finally:
            await pool.execute("DELETE FROM intents WHERE owner_id = ANY($1::bigint[])",
                               [_OWNER, _OTHER])
            await pool.close()

    _run(body())
