"""История падений прокси на НАСТОЯЩЕМ Postgres. ДАННЫЕ СИНТЕТИЧЕСКИЕ.

Что часы простоя считаются «аккаунт × час» и обрезаются окном периода, что
чужие падения не видны и что удалённый из парка прокси остаётся в журнале, —
видно только на живых строках: это целиком арифметика SQL.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_997_991
_OTHER = 990_997_992


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    owners = [_ME, _OTHER]
    await pool.execute(
        "DELETE FROM proxy_outages WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM user_proxies WHERE owner_id = ANY($1::bigint[])", owners)


async def _proxy(pool, owner, label):
    return await pool.fetchval(
        "INSERT INTO user_proxies(owner_id, label, proxy_url, is_active, is_alive)"
        " VALUES($1,$2,$3,TRUE,TRUE) RETURNING id",
        int(owner), label, f"socks5://sintet:{label}@127.0.0.1:1080")


async def _outage(pool, owner, proxy_id, *, accounts, started_days_ago,
                  hours=None):
    await pool.execute(
        "INSERT INTO proxy_outages(owner_id, proxy_id, accounts, started_at,"
        " ended_at) VALUES($1,$2,$3, now() - make_interval(days => $4),"
        " CASE WHEN $5::float IS NULL THEN NULL ELSE"
        "      now() - make_interval(days => $4) + make_interval(mins =>"
        "      ($5 * 60)::int) END)",
        int(owner), int(proxy_id), int(accounts), int(started_days_ago),
        None if hours is None else float(hours))


def test_glavnyi_vinovnik_naverhu():
    async def body():
        import asyncpg
        from services import account_survival as asv
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            bad = await _proxy(pool, _ME, "sintet-bad")
            ok = await _proxy(pool, _ME, "sintet-ok")
            for _ in range(3):
                await _outage(pool, _ME, bad, accounts=5, started_days_ago=3, hours=4)
            await _outage(pool, _ME, ok, accounts=1, started_days_ago=2, hours=1)
            rows = await asv.proxy_downtime_by_proxy(pool, _ME, days=30)
            assert rows[0]["proxy_id"] == bad, rows
            assert rows[0]["outages"] == 3
            # 3 падения × 5 аккаунтов × 4 часа = 60 аккаунто-часов.
            assert 59.0 <= rows[0]["account_hours"] <= 61.0, rows[0]
            assert rows[0]["label"] == "sintet-bad"
            assert rows[1]["account_hours"] < rows[0]["account_hours"]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_otkrytoe_padenie_vidno_i_schitaet_akkaunty():
    async def body():
        import asyncpg
        from services import account_survival as asv
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            pid = await _proxy(pool, _ME, "sintet-down")
            await _outage(pool, _ME, pid, accounts=7, started_days_ago=1)
            row = (await asv.proxy_downtime_by_proxy(pool, _ME, days=30))[0]
            assert row["open_now"] == 1 and row["accounts_now"] == 7, row
            assert row["account_hours"] > 100, "сутки × 7 аккаунтов"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_period_obrezaet_staroe_padenie_po_oknu():
    async def body():
        import asyncpg
        from services import account_survival as asv
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            pid = await _proxy(pool, _ME, "sintet-old")
            # Падение началось 10 дней назад и длится до сих пор.
            await _outage(pool, _ME, pid, accounts=1, started_days_ago=10)
            week = (await asv.proxy_downtime_by_proxy(pool, _ME, days=7))[0]
            month = (await asv.proxy_downtime_by_proxy(pool, _ME, days=30))[0]
            assert week["account_hours"] < month["account_hours"], (week, month)
            assert 160 <= week["account_hours"] <= 172, week
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhie_padeniya_ne_vidny():
    async def body():
        import asyncpg
        from services import account_survival as asv
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            alien = await _proxy(pool, _OTHER, "sintet-alien")
            await _outage(pool, _OTHER, alien, accounts=9, started_days_ago=1, hours=5)
            assert await asv.proxy_downtime_by_proxy(pool, _ME, days=30) == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_udalennyi_proksi_ostaetsya_v_zhurnale():
    async def body():
        import asyncpg
        from services import account_survival as asv
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            pid = await _proxy(pool, _ME, "sintet-gone")
            await _outage(pool, _ME, pid, accounts=2, started_days_ago=2, hours=3)
            await pool.execute("DELETE FROM user_proxies WHERE id=$1", pid)
            row = (await asv.proxy_downtime_by_proxy(pool, _ME, days=30))[0]
            assert row["gone"] is True and row["label"] == "", row
            assert row["outages"] == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
