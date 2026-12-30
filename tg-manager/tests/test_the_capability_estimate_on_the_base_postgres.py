"""Переоценка возможностей — на НАСТОЯЩЕМ Postgres.

Заглушка не покажет главного: запись идёт пачкой с ON CONFLICT (повтор не
плодит строк и обновляет дату), мёртвые и чужие аккаунты в оценку не
попадают, а пороги доверия видны на живых данных.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_558_801
_OTHER = 990_558_802


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM account_capabilities WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])


async def _acc(pool, owner, phone, trust, status="active", active=True):
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, session_str, trust_score, "
        "acc_status, is_active) VALUES($1,$2,'synthetic-not-a-session',$3,$4,$5) "
        "RETURNING id", owner, phone, trust, status, active)


def test_оценка_пишется_и_повтор_не_плодит_строк():
    from services import account_capabilities as ac

    async def body():
        pool = await _pool()
        try:
            acc = await _acc(pool, _ME, "+70000000801", 0.9)
            out = await ac.discover(pool, _ME)
            assert out["updated"] == 1
            row = await pool.fetchrow(
                "SELECT can_dm, can_invite, daily_dm_limit, last_discovery "
                "FROM account_capabilities WHERE account_id=$1", acc)
            assert row["can_dm"] is True and row["can_invite"] is True
            assert row["daily_dm_limit"] == 50
            first = row["last_discovery"]
            await asyncio.sleep(0.05)
            await ac.discover(pool, _ME)
            assert await pool.fetchval(
                "SELECT COUNT(*) FROM account_capabilities WHERE owner_id=$1", _ME) == 1
            again = await pool.fetchval(
                "SELECT last_discovery FROM account_capabilities WHERE account_id=$1", acc)
            assert again >= first
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_низкое_доверие_не_получает_прав():
    from services import account_capabilities as ac

    async def body():
        pool = await _pool()
        try:
            acc = await _acc(pool, _ME, "+70000000802", 0.1)
            await ac.discover(pool, _ME)
            row = await pool.fetchrow(
                "SELECT can_dm, can_invite, daily_dm_limit "
                "FROM account_capabilities WHERE account_id=$1", acc)
            assert row["can_dm"] is False
            assert row["can_invite"] is False
            assert row["daily_dm_limit"] == 5
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_выключенные_и_чужие_аккаунты_не_оцениваются():
    from services import account_capabilities as ac

    async def body():
        pool = await _pool()
        try:
            off = await _acc(pool, _ME, "+70000000803", 0.9, active=False)
            theirs = await _acc(pool, _OTHER, "+70000000804", 0.9)
            out = await ac.discover(pool, _ME)
            assert out["updated"] == 0
            for acc in (off, theirs):
                assert await pool.fetchval(
                    "SELECT COUNT(*) FROM account_capabilities WHERE account_id=$1",
                    acc) == 0
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_заблокированный_аккаунт_теряет_права_при_переоценке():
    from services import account_capabilities as ac

    async def body():
        pool = await _pool()
        try:
            acc = await _acc(pool, _ME, "+70000000805", 0.9)
            await ac.discover(pool, _ME)
            await pool.execute(
                "UPDATE tg_accounts SET acc_status='banned' WHERE id=$1", acc)
            await ac.discover(pool, _ME)
            row = await pool.fetchrow(
                "SELECT can_dm, can_invite FROM account_capabilities WHERE account_id=$1",
                acc)
            assert row["can_dm"] is False and row["can_invite"] is False
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
