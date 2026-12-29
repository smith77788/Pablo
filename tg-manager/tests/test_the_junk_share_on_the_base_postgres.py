"""Приметы заявок и доли по ссылкам — на настоящей базе.

Окно волны и период считаются через `interval` с кастом, а доли — через
`FILTER (WHERE junk)`. Сверка текста запроса не проверяет ни синтаксиса, ни
того, что чужие заявки не попадают в доли владельцу: такой же `interval` без
каста однажды уронил целый шард.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import junk_filter as jf

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = open(
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "schema_v699_join_junk.sql"), encoding="utf-8").read()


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
    name = "junk_" + uuid.uuid4().hex[:10]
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


async def _mark(pool, owner, user, link, junk, ago_days=0):
    await pool.execute(
        """INSERT INTO join_request_marks(owner_id, chat_id, user_id, link_name,
                                          reasons, junk, at)
           VALUES($1, -100, $2, $3, '{}'::text[], $4,
                  now() - ($5::int * interval '1 day'))""",
        owner, user, link, junk, ago_days)


def test_доли_по_ссылкам_считаются_и_только_свои():
    async def body(pool):
        for i in range(30):
            await _mark(pool, ME, 1000 + i, "Блогер", i < 24)
        for i in range(5):
            await _mark(pool, ME, 2000 + i, "Честная", False)
        await _mark(pool, ME, 3000, "Старая", True, ago_days=90)
        for i in range(30):
            await _mark(pool, OTHER, 4000 + i, "Блогер", True)
        out = await jf.by_campaign(pool, ME, days=30)
        by = {c["link_name"]: c for c in out["campaigns"]}
        assert by["Блогер"]["total"] == 30, "чужие заявки в доли попадать не должны"
        assert by["Блогер"]["share"] == 80
        # Пять заявок — доли нет вовсе, и это не ноль процентов.
        assert by["Честная"]["total"] == 5 and by["Честная"]["share"] is None
        assert "Старая" not in by, "за пределами периода заявок быть не должно"
    _run(_with_db(body))


def test_волна_считается_по_своей_ссылке_и_своему_окну():
    async def body(pool):
        for i in range(25):
            await _mark(pool, ME, 1000 + i, "Блогер", False)
        for i in range(25):
            await _mark(pool, ME, 2000 + i, "Другая", False)
        await _mark(pool, ME, 3000, "Блогер", False, ago_days=1)
        n = await jf.wave_size(pool, ME, "Блогер")
        assert n == 25, "вчерашние заявки и чужая ссылка в волну не входят"
        assert await jf.wave_size(pool, OTHER, "Блогер") == 0
    _run(_with_db(body))


def test_приметы_перезаписываются_а_не_двоятся():
    class Bot:
        async def get_user_profile_photos(self, **kw):
            return type("R", (), {"total_count": 0})()

    cjr = {"chat": {"id": -100}, "from": {"id": 10},
           "invite_link": {"name": "Блогер"}}

    async def body(pool):
        # Человек подал заявку, её отклонили, он подал снова: строка та же.
        await jf.note(pool, Bot(), ME, cjr)
        await jf.note(pool, Bot(), ME, cjr)
        rows = await pool.fetchval(
            "SELECT count(*) FROM join_request_marks WHERE owner_id=$1 AND user_id=10", ME)
        assert rows == 1, "вторая заявка того же человека — та же строка"
    _run(_with_db(body))
