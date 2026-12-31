"""Журнал наполнения фермы на НАСТОЯЩЕМ Postgres.

ДАННЫЕ СИНТЕТИЧЕСКИЕ. Замыслы 1, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_101
_ALIEN = 990_998_102


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    for uid in (_ME, _ALIEN):
        await pool.execute(
            "DELETE FROM farm_post_log WHERE owner_id=$1", uid)
        await pool.execute(
            "DELETE FROM farm_resources WHERE owner_id=$1", uid)


async def _seed(pool):
    await _clean(pool)
    ids = {}
    for name, status in (("Полный", "warming"), ("Пустой", "ready"),
                         ("Готов к выдаче", "transferred")):
        ids[name] = await pool.fetchval(
            "INSERT INTO farm_resources(owner_id, kind, status, title) "
            "VALUES($1,'channel',$2,$3) RETURNING id", _ME, status, name)
    alien = await pool.fetchval(
        "INSERT INTO farm_resources(owner_id, kind, status, title) "
        "VALUES($1,'channel','warming','ЧУЖОЙ') RETURNING id", _ALIEN)
    # Два успешных поста, один отказ и один занятый слот без исхода.
    await pool.execute(
        "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, posted_at, ok) "
        "VALUES($1,$2,now() - interval '2 hours',now() - interval '2 hours',TRUE)",
        ids["Полный"], _ME)
    await pool.execute(
        "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, posted_at, ok) "
        "VALUES($1,$2,now() - interval '1 hour',now() - interval '1 hour',TRUE)",
        ids["Полный"], _ME)
    await pool.execute(
        "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, ok, error) "
        "VALUES($1,$2,now() - interval '30 minutes',FALSE,'CHAT_WRITE_FORBIDDEN')",
        ids["Пустой"], _ME)
    await pool.execute(
        "INSERT INTO farm_post_log(resource_id, owner_id, slot_at) "
        "VALUES($1,$2,now())", ids["Пустой"], _ME)
    await pool.execute(
        "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, ok, error) "
        "VALUES($1,$2,now(),FALSE,'ЧУЖАЯ ОШИБКА')", alien, _ALIEN)
    return ids


def test_schitayutsya_svoi_ischody_i_molchashchie_resursy():
    import asyncpg
    from services import resource_farm as rf

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _seed(pool)
            data = await rf.posting_health(pool, _ME, days=7)
            await _clean(pool)
            return data
        finally:
            await pool.close()

    d = _run(go())
    assert (d["posted"], d["failed"], d["waiting"]) == (2, 1, 1), d
    # «Готов к выдаче» уже не ведётся, поэтому в молчащие не попадает.
    assert d["silent_resources"] == 1, "пустым считается только ведомый ресурс"
    assert d["failures"][0]["words"] == "аккаунту запрещено писать в этот ресурс"
    assert "ЧУЖАЯ ОШИБКА" not in json.dumps(d, ensure_ascii=False)
    assert d["words"].startswith("ушло постов 2; не ушло 1")


def test_staroe_okno_ne_tashchit_svezhie_otkazy():
    import asyncpg
    from services import resource_farm as rf

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            ids = await _seed(pool)
            # Отказ двухлетней давности в окно семи дней попадать не должен.
            await pool.execute(
                "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, ok, "
                "error, created_at) VALUES($1,$2,now() - interval '700 days',"
                "FALSE,'СТАРЫЙ СБОЙ', now() - interval '700 days')",
                ids["Полный"], _ME)
            data = await rf.posting_health(pool, _ME, days=7)
            await _clean(pool)
            return data
        finally:
            await pool.close()

    d = _run(go())
    assert d["failed"] == 1 and d["failed_total"] == 1
    assert "СТАРЫЙ СБОЙ" not in json.dumps(d, ensure_ascii=False)
