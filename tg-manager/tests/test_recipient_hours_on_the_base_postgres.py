"""Часы подписчика копятся и считаются на настоящей базе.

Счётчик часа — UPSERT с инкрементом, охват — запрос с CTE, порогом и JOIN на
ботов владельца. Сверка текста запроса не проверяет ни синтаксис, ни то, что
чужие подписчики не попадают в охват владельца. Здесь сеются двое ботов,
чужой владелец и подписчик, написавший слишком мало.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import uuid

import pytest

from services import subscriber_hours as sh

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = [
    """CREATE TABLE managed_bots(bot_id bigint PRIMARY KEY, added_by bigint NOT NULL,
           deleted_at timestamptz)""",
    """CREATE TABLE bot_user_hours(bot_id bigint NOT NULL, user_id bigint NOT NULL,
           hour smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
           n integer NOT NULL DEFAULT 0,
           PRIMARY KEY (bot_id, user_id, hour))""",
]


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
    name = "subhours_" + uuid.uuid4().hex[:10]
    admin = await asyncpg.connect(DSN)
    await admin.execute(f'CREATE DATABASE "{name}"')
    pool = None
    try:
        pool = await asyncpg.create_pool(_db(name), min_size=1, max_size=2)
        for ddl in _SCHEMA:
            await pool.execute(ddl)
        return await body(pool)
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


async def _seed(pool, bot_id: int, user_id: int, offset: int, loud: int = 6):
    """Сутки человека со смещением `offset`: молчит с полуночи до шести."""
    base = dt.datetime(2031, 3, 10, tzinfo=dt.timezone.utc)
    for hour in range(24):
        times = 1 if (hour + offset) % 24 < 6 else loud
        for _ in range(times):
            await sh.note(pool, bot_id, user_id, base.replace(hour=hour))


def test_часы_копятся_и_выдают_пояс():
    async def body(pool):
        await pool.execute("INSERT INTO managed_bots(bot_id, added_by) VALUES(10, $1)", ME)
        await _seed(pool, 10, 900, 10)  # Владивосток
        # Счётчик именно инкрементируется, а не перезаписывается.
        n = await pool.fetchval(
            "SELECT n FROM bot_user_hours WHERE bot_id=10 AND user_id=900 AND hour=23")
        assert n == 6, f"час записан {n} раз вместо шести"
        rows = await pool.fetchval(
            "SELECT count(*) FROM bot_user_hours WHERE bot_id=10 AND user_id=900")
        assert rows == 24, "строк на человека должно быть не больше суток"
        assert await sh.zone_for(pool, 10, 900) == "Etc/GMT-10"
        # Тот, кто не писал вовсе, пояса не получает.
        assert await sh.zone_for(pool, 10, 901) is None
    _run(_with_db(body))


def test_охват_считает_только_своих():
    async def body(pool):
        await pool.execute("INSERT INTO managed_bots(bot_id, added_by) VALUES(10, $1)", ME)
        await pool.execute("INSERT INTO managed_bots(bot_id, added_by) VALUES(11, $1)", ME)
        await pool.execute("INSERT INTO managed_bots(bot_id, added_by) VALUES(12, $1)", OTHER)
        await pool.execute(
            "INSERT INTO managed_bots(bot_id, added_by, deleted_at) VALUES(13, $1, now())", ME)
        await _seed(pool, 10, 900, 3)    # мой, время знаем
        await _seed(pool, 11, 901, -5)   # мой у второго бота, время знаем
        await _seed(pool, 12, 902, 3)    # ЧУЖОЙ — в мой охват попасть не должен
        await _seed(pool, 13, 903, 3)    # бот удалён — тоже мимо
        await sh.note(pool, 10, 904)     # написал один раз: времени не знаем
        got = await sh.coverage_for_owner(pool, ME)
        assert got == {"known": 2, "seen": 3, "unknown": 1}, got
        # Охват по одному боту считает то же самое.
        assert await sh.coverage(pool, 10) == {"known": 1, "seen": 2, "unknown": 1}
        assert (await sh.coverage_for_owner(pool, OTHER))["known"] == 1
    _run(_with_db(body))
