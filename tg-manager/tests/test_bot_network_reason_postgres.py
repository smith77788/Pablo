"""Разбивка причин неработающих ботов сети (organism.world._bots) на живой PG.

Экран сети и подсказка мозга должны называть ПРИЧИНУ, а не просто «неактивен»:
отозванный токен, зависший вебхук и намеренная пауза считаются раздельно, по
тем же колонкам здоровья (schema_v198), что пишет опрос ботов.
"""
from __future__ import annotations

import asyncio
import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 970315


async def _load_schema(conn) -> None:
    os.chdir(ROOT)
    for f in ["schema.sql"] + sorted(
        glob.glob("schema_v*.sql"),
        key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1)),
    ):
        try:
            await conn.execute(open(f, encoding="utf-8").read())
        except Exception:
            pass


def test_bots_breakdown_counts_by_reason():
    import asyncpg

    from services.organism import world

    async def go():
        conn = await asyncpg.connect(DSN)
        await _load_schema(conn)
        await conn.close()
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", OWNER)
            # bot_id, is_active, fail_streak, last_error
            rows = [
                (5001, True, 0, None),            # жив
                (5002, True, 0, None),            # жив
                (5003, False, 3, "unauthorized"),  # токен отозван (снят из работы)
                (5004, True, 2, "conflict"),       # вебхук перехватывает (активен)
                (5005, False, 0, None),            # владелец поставил на паузу
            ]
            for bid, act, streak, err in rows:
                await pool.execute(
                    "INSERT INTO managed_bots(bot_id, token, username, is_active, "
                    "added_by, fail_streak, last_error) "
                    "VALUES($1,$2,$3,$4,$5,$6,$7)",
                    bid, f"tok_{bid}", f"b{bid}", act, OWNER, streak, err)
            out = await world._bots(pool, OWNER)
            await pool.execute("DELETE FROM managed_bots WHERE added_by=$1", OWNER)
            return out
        finally:
            await pool.close()

    out = asyncio.run(go())
    assert out["total"] == 5
    assert out["active"] == 3
    assert out["inactive"] == 2        # 5003 (токен) + 5005 (пауза)
    assert out["broken_token"] == 1    # 5003
    assert out["broken_webhook"] == 1  # 5004
    assert out["paused"] == 1          # 5005, НЕ 5003 (у того unauthorized)
