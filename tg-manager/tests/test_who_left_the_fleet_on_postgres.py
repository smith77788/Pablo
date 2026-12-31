"""Журнал выбытия на НАСТОЯЩЕМ Postgres. ДАННЫЕ СИНТЕТИЧЕСКИЕ."""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres")

_ME = 990_998_001
_OTHER = 990_998_002


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _clean(pool):
    owners = [_ME, _OTHER]
    await pool.execute(
        "DELETE FROM account_dropouts WHERE owner_id = ANY($1::bigint[])", owners)
    await pool.execute(
        "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", owners)


async def _account(pool, owner, username):
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, username, is_active)"
        " VALUES($1,$2,'ENC:sintet',$3,TRUE) RETURNING id",
        int(owner), f"+7999{owner % 1000000:06d}{abs(hash(username)) % 100:02d}",
        username)


async def _drop(pool, owner, account_id, status, *, days_ago=1):
    await pool.execute(
        "INSERT INTO account_dropouts(account_id, owner_id, acc_status,"
        " detected_at, notified_at) VALUES($1,$2,$3,"
        " now() - make_interval(days => $4), now())",
        int(account_id), int(owner), status, int(days_ago))


def test_vybyvshie_vidny_s_prichinami_i_schetom():
    async def body():
        import asyncpg
        from services import account_monitor as am
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            a1 = await _account(pool, _ME, "sintet_one")
            a2 = await _account(pool, _ME, "sintet_two")
            await _drop(pool, _ME, a1, "banned", days_ago=2)
            await _drop(pool, _ME, a2, "banned", days_ago=3)
            d = await am.dropouts(pool, _ME, days=30)
            assert d["total"] == 2, d
            assert d["by_reason"][0]["count"] == 2
            assert d["by_reason"][0]["reason"] == "аккаунт заблокирован Telegram"
            assert {r["label"] for r in d["rows"]} == {"@sintet_one", "@sintet_two"}
            assert all(r["gone"] is False for r in d["rows"])
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_chuzhie_poteri_ne_vidny():
    async def body():
        import asyncpg
        from services import account_monitor as am
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            alien = await _account(pool, _OTHER, "sintet_alien")
            await _drop(pool, _OTHER, alien, "banned")
            d = await am.dropouts(pool, _ME, days=30)
            assert d["rows"] == [] and d["total"] == 0, d
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_period_otrezaet_staroe():
    async def body():
        import asyncpg
        from services import account_monitor as am
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            acc = await _account(pool, _ME, "sintet_old")
            await _drop(pool, _ME, acc, "deleted", days_ago=40)
            assert (await am.dropouts(pool, _ME, days=7))["total"] == 0
            assert (await am.dropouts(pool, _ME, days=90))["total"] == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_stertaya_kartochka_ne_delaet_stroku_pustoi():
    async def body():
        import asyncpg
        from services import account_monitor as am
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await _clean(pool)
            acc = await _account(pool, _ME, "sintet_gone")
            await _drop(pool, _ME, acc, "deactivated")
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", acc)
            row = (await am.dropouts(pool, _ME, days=30))["rows"][0]
            assert row["gone"] is True, row
            assert row["label"] == f"Аккаунт #{acc}"
            assert row["reason"] == "аккаунт удалён или отключён в Telegram"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
