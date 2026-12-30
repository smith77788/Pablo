"""Журнал ограничений — на НАСТОЯЩЕМ Postgres.

Проверяется то, чего заглушка не покажет: срез по важности и по аккаунту
считает база, чужие записи в журнал владельца не попадают, а имя аккаунта
подставляется только своё.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME = 990_558_501
_OTHER = 990_558_502


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await _clean(pool)
    return pool


async def _clean(pool):
    await pool.execute(
        "DELETE FROM restriction_events WHERE owner_id = ANY($1::bigint[])",
        [_ME, _OTHER])
    await pool.execute(
        "DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [_ME, _OTHER])


async def _acc(pool, owner, phone, name):
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id, phone, first_name, session_str) "
        "VALUES($1,$2,$3,'synthetic-not-a-session') RETURNING id",
        owner, phone, name)


async def _ev(pool, owner, acc, kind, sev):
    await pool.execute(
        "INSERT INTO restriction_events(owner_id, account_id, event_type, severity) "
        "VALUES($1,$2,$3,$4)", owner, acc, kind, sev)


def test_срез_по_важности_считает_база():
    async def body():
        pool = await _pool()
        try:
            acc = await _acc(pool, _ME, "+70000000501", "Первый")
            await _ev(pool, _ME, acc, "flood_wait", "warning")
            await _ev(pool, _ME, acc, "ban", "critical")
            crit = await pool.fetchval(
                "SELECT COUNT(*) FROM restriction_events "
                "WHERE owner_id=$1 AND ($2 = '' OR severity = $2)", _ME, "critical")
            assert crit == 1
            allrows = await pool.fetchval(
                "SELECT COUNT(*) FROM restriction_events "
                "WHERE owner_id=$1 AND ($2 = '' OR severity = $2)", _ME, "")
            assert allrows == 2
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужие_записи_в_журнал_не_попадают():
    async def body():
        pool = await _pool()
        try:
            mine = await _acc(pool, _ME, "+70000000502", "Мой")
            theirs = await _acc(pool, _OTHER, "+70000000503", "Чужой")
            await _ev(pool, _ME, mine, "ban", "critical")
            await _ev(pool, _OTHER, theirs, "ban", "critical")
            rows = await pool.fetch(
                "SELECT account_id FROM restriction_events WHERE owner_id=$1", _ME)
            assert [r["account_id"] for r in rows] == [mine]
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_имя_подставляется_только_своего_аккаунта():
    async def body():
        pool = await _pool()
        try:
            theirs = await _acc(pool, _OTHER, "+70000000504", "Чужой")
            # Событие владельца, но указывает на чужой аккаунт: имени не
            # должно быть видно, иначе джойн раскрывает чужую карточку.
            await _ev(pool, _ME, theirs, "ban", "critical")
            row = await pool.fetchrow(
                """SELECT a.first_name FROM restriction_events re
                   LEFT JOIN tg_accounts a
                          ON a.id = re.account_id AND a.owner_id = re.owner_id
                   WHERE re.owner_id=$1""", _ME)
            assert row["first_name"] is None
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_свод_по_аккаунтам_ранжирует_по_числу_записей():
    async def body():
        pool = await _pool()
        try:
            a1 = await _acc(pool, _ME, "+70000000505", "Шумный")
            a2 = await _acc(pool, _ME, "+70000000506", "Тихий")
            for _ in range(3):
                await _ev(pool, _ME, a1, "flood_wait", "warning")
            await _ev(pool, _ME, a2, "flood_wait", "warning")
            rows = await pool.fetch(
                """SELECT account_id, COUNT(*) AS n FROM restriction_events
                   WHERE owner_id=$1 AND account_id IS NOT NULL
                   GROUP BY account_id ORDER BY COUNT(*) DESC LIMIT 5""", _ME)
            assert [r["account_id"] for r in rows] == [a1, a2]
            assert rows[0]["n"] == 3
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
