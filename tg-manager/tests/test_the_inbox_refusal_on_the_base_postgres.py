"""Отказ из переписки — на настоящей базе.

Реестр «не писать» ключуется парой (владелец, цель) и нормализует её: сверка
текста кода не проверяет ни того, что отметка не задваивается, ни того, что
чужой владелец её не видит.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import contact_opt_out as coo

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555
PEER = 424242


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
    name = "optout_" + uuid.uuid4().hex[:10]
    admin = await asyncpg.connect(DSN)
    await admin.execute(f'CREATE DATABASE "{name}"')
    pool = None
    try:
        pool = await asyncpg.create_pool(_db(name), min_size=1, max_size=2)
        return await body(pool)
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


def test_отметка_ставится_снимается_и_не_двоится():
    async def body(pool):
        assert await coo.add(pool, ME, str(PEER), reason="попросил не писать в переписке",
                             source="inbox") == str(PEER)
        assert await coo.is_opted_out(pool, ME, str(PEER)) is True
        # Второй тап по той же переписке не должен ломаться на ключе.
        assert await coo.add(pool, ME, str(PEER), source="inbox") == str(PEER)
        n = await pool.fetchval(
            "SELECT COUNT(*) FROM contact_opt_out WHERE owner_id=$1 AND target=$2",
            ME, str(PEER))
        assert n == 1
        assert await coo.is_opted_out(pool, OTHER, str(PEER)) is False, "реестр у каждого свой"
        assert await coo.remove(pool, ME, str(PEER)) is True
        assert await coo.is_opted_out(pool, ME, str(PEER)) is False
    _run(_with_db(body))


def test_причина_первой_отметки_не_затирается_пустой():
    async def body(pool):
        await coo.add(pool, ME, str(PEER), reason="попросил не писать в переписке",
                      source="inbox")
        await coo.add(pool, ME, str(PEER), source="inbox")
        got = await pool.fetchval(
            "SELECT reason FROM contact_opt_out WHERE owner_id=$1 AND target=$2",
            ME, str(PEER))
        assert got == "попросил не писать в переписке"
    _run(_with_db(body))
