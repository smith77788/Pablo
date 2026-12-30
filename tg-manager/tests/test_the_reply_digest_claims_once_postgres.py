"""Отметка итога по ответам — на настоящей базе.

Итог обязан уйти ровно один раз: обходов много, процессов может быть два, а
второе такое же сообщение владельцу — это шум, из-за которого перестают читать
и нужные.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import campaign_reply_digest as crd

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME = 7412345678

_SCHEMA = """
CREATE TABLE dm_campaigns (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    name TEXT,
    status TEXT,
    sent_count INT DEFAULT 0,
    finished_at TIMESTAMPTZ,
    replies_reported_at TIMESTAMPTZ
);
"""


def _run(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _db(name: str) -> str:
    from urllib.parse import urlsplit, urlunsplit
    p = urlsplit(DSN)
    return urlunsplit((p.scheme, p.netloc, "/" + name, p.query, p.fragment))


async def _with_db(body):
    import asyncpg
    name = "digest_" + uuid.uuid4().hex[:10]
    admin = await asyncpg.connect(DSN)
    await admin.execute(f'CREATE DATABASE "{name}"')
    pool = None
    try:
        pool = await asyncpg.create_pool(_db(name), min_size=1, max_size=2)
        await pool.execute(_SCHEMA)
        return await body(pool)
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


async def _campaign(pool, *, status="done", days_ago=10, sent=100):
    return await pool.fetchval(
        "INSERT INTO dm_campaigns(owner_id, name, status, sent_count, finished_at) "
        "VALUES($1,'Весна',$2,$3, now() - ($4::int * interval '1 day')) RETURNING id",
        ME, status, sent, days_ago)


def test_итог_забирается_один_раз():
    async def body(pool):
        cid = await _campaign(pool)
        first = await pool.fetch(crd._CLAIM_SQL)
        assert [int(r["id"]) for r in first] == [cid]
        assert await pool.fetch(crd._CLAIM_SQL) == [], "второй обход не должен брать её снова"
        # Снятая отметка возвращает кампанию в очередь: очередь могла не взять.
        await pool.execute("UPDATE dm_campaigns SET replies_reported_at=NULL WHERE id=$1", cid)
        assert [int(r["id"]) for r in await pool.fetch(crd._CLAIM_SQL)] == [cid]
    _run(_with_db(body))


def test_слишком_свежая_и_слишком_маленькая_не_берутся():
    async def body(pool):
        await _campaign(pool, days_ago=1)                      # ещё рано
        await _campaign(pool, sent=5)                          # мерить не на чем
        await _campaign(pool, status="running")                # ещё идёт
        assert await pool.fetch(crd._CLAIM_SQL) == []
    _run(_with_db(body))
