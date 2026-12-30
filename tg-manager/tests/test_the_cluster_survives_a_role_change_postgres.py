"""Кластер переживает смену роли — на НАСТОЯЩЕМ Postgres.

Это регрессия к ошибке: ручка роли записывала кластер значением по
умолчанию, и смена роли стирала группу бота. Проверяется самим запросом,
которым ручка пишет: с кластером — меняет оба поля, без кластера — только
роль.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME, _OTHER = 990_558_001, 990_558_002
_BOT = 778_890_301

SQL = ("UPDATE managed_bots SET bot_role=$1, cluster=COALESCE($2, cluster) "
       "WHERE bot_id=$3 AND added_by=$4 AND deleted_at IS NULL")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)
    await pool.execute("DELETE FROM clusters WHERE owner_id = ANY($1::bigint[])",
                       [_ME, _OTHER])
    await pool.execute(
        "INSERT INTO managed_bots(bot_id, token, username, added_by, bot_role, cluster) "
        "VALUES($1,$2,'net_bot',$3,'general','север')",
        _BOT, f"{_BOT}:test-only", _ME)
    return pool


async def _clean(pool):
    await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", _BOT)
    await pool.execute("DELETE FROM clusters WHERE owner_id = ANY($1::bigint[])",
                       [_ME, _OTHER])


def test_смена_одной_роли_кластер_не_трогает():
    async def body():
        pool = await _pool()
        try:
            await pool.execute(SQL, "entry", None, _BOT, _ME)
            row = await pool.fetchrow(
                "SELECT bot_role, cluster FROM managed_bots WHERE bot_id=$1", _BOT)
            assert row["bot_role"] == "entry"
            assert row["cluster"] == "север", "группа бота обязана пережить смену роли"
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_присланный_кластер_записывается():
    async def body():
        pool = await _pool()
        try:
            await pool.execute(SQL, "entry", "юг", _BOT, _ME)
            row = await pool.fetchrow(
                "SELECT bot_role, cluster FROM managed_bots WHERE bot_id=$1", _BOT)
            assert (row["bot_role"], row["cluster"]) == ("entry", "юг")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_чужой_бот_не_меняется():
    async def body():
        pool = await _pool()
        try:
            await pool.execute(SQL, "entry", "юг", _BOT, _OTHER)
            row = await pool.fetchrow(
                "SELECT bot_role, cluster FROM managed_bots WHERE bot_id=$1", _BOT)
            assert (row["bot_role"], row["cluster"]) == ("general", "север")
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())


def test_имя_кластера_живёт_одной_строкой_на_владельца():
    async def body():
        pool = await _pool()
        try:
            for _ in range(2):
                await pool.execute(
                    "INSERT INTO clusters(owner_id, name) VALUES($1,$2) "
                    "ON CONFLICT (owner_id, name) DO NOTHING", _ME, "север")
            n = await pool.fetchval(
                "SELECT COUNT(*) FROM clusters WHERE owner_id=$1 AND name=$2", _ME, "север")
            assert n == 1
        finally:
            await _clean(pool)
            await pool.close()

    _run(body())
