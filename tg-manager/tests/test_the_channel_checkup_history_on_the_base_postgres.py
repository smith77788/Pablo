"""История разборов канала — на НАСТОЯЩЕМ Postgres.

Заглушка не покажет главного: jsonb-поля разбора возвращаются объектами, а
не строками, свежий разбор идёт первым, и чужой разбор в выборку человека
не попадает и по номеру не открывается.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_ME, _OTHER = 990_557_701, 990_557_702


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute(
        "DELETE FROM channel_checkups WHERE user_id = ANY($1::bigint[])", [_ME, _OTHER])
    return pool


async def _mk(pool, user_id, username, *, fix=("мало постов",)):
    return await pool.fetchval(
        "INSERT INTO channel_checkups(token, user_id, username, report, snapshot) "
        "VALUES($1,$2,$3,$4::jsonb,$5::jsonb) RETURNING id",
        secrets.token_urlsafe(9), user_id, username,
        json.dumps({"title": username, "fix": list(fix), "members": 12}, ensure_ascii=False),
        json.dumps({"username": username}, ensure_ascii=False))


def test_разбор_возвращается_объектом_а_не_строкой():
    from services import channel_checkup as ck

    async def body():
        pool = await _pool()
        try:
            await _mk(pool, _ME, "alpha")
            rows = await ck.recent(pool, _ME, 10)
            assert len(rows) == 1
            assert isinstance(rows[0]["report"], dict)
            assert rows[0]["report"]["fix"] == ["мало постов"]
        finally:
            await pool.close()

    _run(body())


def test_свежий_разбор_идёт_первым():
    from services import channel_checkup as ck

    async def body():
        pool = await _pool()
        try:
            await _mk(pool, _ME, "alpha")
            await _mk(pool, _ME, "beta")
            rows = await ck.recent(pool, _ME, 10)
            assert [r["username"] for r in rows] == ["beta", "alpha"]
        finally:
            await pool.close()

    _run(body())


def test_чужой_разбор_не_виден_и_не_открывается():
    from services import channel_checkup as ck

    async def body():
        pool = await _pool()
        try:
            alien = await _mk(pool, _OTHER, "gamma")
            assert await ck.recent(pool, _ME, 10) == []
            assert await ck.get(pool, alien, _ME) is None
            assert await ck.get(pool, alien, _OTHER) is not None
        finally:
            await pool.close()

    _run(body())
