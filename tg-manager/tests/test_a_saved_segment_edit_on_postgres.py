"""Правка сохранённого сегмента на НАСТОЯЩЕМ Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 3, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_301
_ALIEN = 990_998_302


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_imya_i_otbor_menyayutsya_a_chuzhoi_segment_net():
    import asyncpg
    from services.contacts_hub import repository as repo

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute(
                "DELETE FROM saved_segments WHERE owner_id = ANY($1::bigint[])",
                [_ME, _ALIEN])
            sid = await repo.save_segment(pool, _ME, "Старое имя", {"tag": "клиенты"})
            renamed = await repo.update_segment(pool, _ME, sid, name="Новое имя")
            retuned = await repo.update_segment(pool, _ME, sid,
                                                filters={"tag": "партнёры"})
            alien = await repo.update_segment(pool, _ALIEN, sid, name="Чужое")
            after = await pool.fetchrow(
                "SELECT name, filters FROM saved_segments WHERE id=$1", sid)
            await pool.execute("DELETE FROM saved_segments WHERE id=$1", sid)
            return renamed, retuned, alien, dict(after)
        finally:
            await pool.close()

    renamed, retuned, alien, after = _run(go())
    assert renamed["name"] == "Новое имя"
    # Переименование не стирает отбор, а правка отбора не стирает имя.
    assert renamed["filters"].get("tag") == "клиенты", renamed
    assert retuned["name"] == "Новое имя" and retuned["filters"]["tag"] == "партнёры"
    assert alien is None, "чужой сегмент не находится и не меняется"
    assert after["name"] == "Новое имя"


def test_propavshii_segment_otvechaet_pustotoi():
    import asyncpg
    from services.contacts_hub import repository as repo

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            sid = await repo.save_segment(pool, _ME, "Исчезнет", {})
            await pool.execute("DELETE FROM saved_segments WHERE id=$1", sid)
            return await repo.update_segment(pool, _ME, sid, name="Поздно")
        finally:
            await pool.close()

    assert _run(go()) is None
