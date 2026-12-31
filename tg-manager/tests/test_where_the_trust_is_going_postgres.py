"""Падение доверия на НАСТОЯЩЕМ Postgres: оконные функции считают первый и
последний замер в окне периода. ДАННЫЕ СИНТЕТИЧЕСКИЕ."""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_011
_OTHER = 990_998_012


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    owners = [_ME, _OTHER]
    await pool.execute(
        "DELETE FROM account_trust_history WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", owners)


async def _account(pool, owner, username):
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, username, is_active)"
        " VALUES($1,$2,'ENC:sintet',$3,TRUE) RETURNING id",
        int(owner), f"+7998{owner % 1000000:06d}{abs(hash(username)) % 100:02d}",
        username)


async def _point(pool, owner, account_id, score, *, days_ago):
    await pool.execute(
        "INSERT INTO account_trust_history(account_id, owner_id, trust_score,"
        " recorded_at) VALUES($1,$2,$3, now() - make_interval(days => $4))",
        int(account_id), int(owner), float(score), int(days_ago))


def test_padenie_vidno_i_nazvano_s_napravleniem():
    async def body():
        import asyncpg
        from services import trust_engine as te
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            acc = await _account(pool, _ME, "sintet_fall")
            await _point(pool, _ME, acc, 0.95, days_ago=10)
            await _point(pool, _ME, acc, 0.80, days_ago=5)
            await _point(pool, _ME, acc, 0.60, days_ago=1)
            row = (await te.falling(pool, _ME, days=14))["rows"][0]
            assert row["was"] == 95 and row["now"] == 60, row
            assert row["drop"] == 35 and row["points"] == 3
            assert row["words"] == "доверие упало с 95% до 60%"
            assert row["label"] == "@sintet_fall"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_rost_v_spisok_padenii_ne_popadaet():
    async def body():
        import asyncpg
        from services import trust_engine as te
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            acc = await _account(pool, _ME, "sintet_rise")
            await _point(pool, _ME, acc, 0.20, days_ago=9)
            await _point(pool, _ME, acc, 0.75, days_ago=1)
            assert (await te.falling(pool, _ME, days=14))["rows"] == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_odna_tochka_padeniem_ne_schitaetsya():
    async def body():
        import asyncpg
        from services import trust_engine as te
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            acc = await _account(pool, _ME, "sintet_one_point")
            await _point(pool, _ME, acc, 0.10, days_ago=1)
            assert (await te.falling(pool, _ME, days=14))["rows"] == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_okno_perioda_menyaet_otschet():
    async def body():
        import asyncpg
        from services import trust_engine as te
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            acc = await _account(pool, _ME, "sintet_window")
            await _point(pool, _ME, acc, 0.99, days_ago=20)
            await _point(pool, _ME, acc, 0.70, days_ago=5)
            await _point(pool, _ME, acc, 0.60, days_ago=1)
            wide = (await te.falling(pool, _ME, days=30))["rows"][0]
            narrow = (await te.falling(pool, _ME, days=7))["rows"][0]
            assert wide["was"] == 99 and narrow["was"] == 70, (wide, narrow)
            assert wide["drop"] > narrow["drop"]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhaya_istoriya_ne_vidna():
    async def body():
        import asyncpg
        from services import trust_engine as te
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            alien = await _account(pool, _OTHER, "sintet_alien_trust")
            await _point(pool, _OTHER, alien, 0.90, days_ago=6)
            await _point(pool, _OTHER, alien, 0.30, days_ago=1)
            assert (await te.falling(pool, _ME, days=14))["rows"] == []
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
