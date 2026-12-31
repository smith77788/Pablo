"""История всплесков на НАСТОЯЩЕМ Postgres. ДАННЫЕ СИНТЕТИЧЕСКИЕ."""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_021
_BOT = 880_998_021
_BOT_ALIEN = 880_998_022


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    await pool.execute(
        "DELETE FROM bot_flood_events WHERE bot_id = ANY($1::bigint[])",
        [_BOT, _BOT_ALIEN])


async def _episode(pool, bot_id, *, peak, suspected, mode, status="ended",
                   days_ago=1, minutes=20):
    await pool.execute(
        "INSERT INTO bot_flood_events(bot_id, owner_id, started_at, last_at,"
        " peak_per_min, suspected_count, mode, status)"
        " VALUES($1,$2, now() - make_interval(days => $3),"
        " now() - make_interval(days => $3) + make_interval(mins => $4),"
        " $5,$6,$7,$8)",
        int(bot_id), _ME, int(days_ago), int(minutes), int(peak), int(suspected),
        mode, status)


def test_proshedshie_vspleski_vidny_s_ishodom():
    async def body():
        import asyncpg
        from services import flood_guard as fg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            await _episode(pool, _BOT, peak=120, suspected=0, mode="off",
                           days_ago=3, minutes=25)
            await _episode(pool, _BOT, peak=80, suspected=40, mode="block",
                           days_ago=1, minutes=10)
            rows = (await fg.episodes(pool, _BOT, days=30))["rows"]
            assert len(rows) == 2, rows
            # Новые сверху.
            assert rows[0]["peak_per_min"] == 80 and rows[0]["suspected_count"] == 40
            assert rows[0]["length_min"] == 10
            assert "наблюдение было выключено" in rows[1]["words"], rows[1]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhoi_bot_v_istoriyu_ne_popadaet():
    async def body():
        import asyncpg
        from services import flood_guard as fg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            await _episode(pool, _BOT_ALIEN, peak=999, suspected=1, mode="block")
            assert (await fg.episodes(pool, _BOT, days=30))["rows"] == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_period_otrezaet_staroe():
    async def body():
        import asyncpg
        from services import flood_guard as fg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            await _episode(pool, _BOT, peak=50, suspected=0, mode="detect",
                           days_ago=45)
            assert (await fg.episodes(pool, _BOT, days=7))["rows"] == []
            assert len((await fg.episodes(pool, _BOT, days=90))["rows"]) == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_idushchii_vsplesk_pomechen_statusom():
    async def body():
        import asyncpg
        from services import flood_guard as fg
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            await _episode(pool, _BOT, peak=60, suspected=3, mode="protect",
                           status="active", days_ago=0, minutes=2)
            row = (await fg.episodes(pool, _BOT, days=30))["rows"][0]
            assert row["status"] == "active", row
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
