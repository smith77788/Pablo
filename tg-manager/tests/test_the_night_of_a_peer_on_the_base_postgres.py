"""Ночь собеседника считается на настоящей базе.

Гистограмма часов — запрос с `AT TIME ZONE`, `ANY($2::bigint[])` и окном в
днях. Сверка текста запроса не проверяет ни синтаксиса, ни того, что чужие
входящие не попадают в ответ владельцу: однажды такой же `interval` без каста
уронил целый шард. Здесь сеются чужой владелец и сообщения старше окна.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import uuid

import pytest

from services import peer_night

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = [
    """CREATE TABLE managed_bots(bot_id bigint PRIMARY KEY, added_by bigint NOT NULL)""",
    """CREATE TABLE bot_user_hours(bot_id bigint NOT NULL, user_id bigint NOT NULL,
           hour smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
           n integer NOT NULL DEFAULT 0, PRIMARY KEY (bot_id, user_id, hour))""",
    """CREATE TABLE inbox_messages(id bigserial PRIMARY KEY, owner_id bigint NOT NULL,
           account_id bigint NOT NULL, peer_user_id bigint NOT NULL,
           msg_id bigint NOT NULL, text_enc text,
           msg_date timestamptz NOT NULL DEFAULT now(),
           is_read boolean NOT NULL DEFAULT false)""",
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
    name = "peernight_" + uuid.uuid4().hex[:10]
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


async def _seed(pool, owner: int, peer: int, offset: int, days_ago: int = 1):
    """Сутки человека со смещением `offset`: молчит с полуночи до шести."""
    base = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago)
    base = base.replace(minute=0, second=0, microsecond=0)
    n = 0
    for hour in range(24):
        if (hour + offset) % 24 < 6:
            continue
        for _ in range(3):
            n += 1
            await pool.execute(
                """INSERT INTO inbox_messages(owner_id, account_id, peer_user_id,
                                              msg_id, msg_date)
                   VALUES($1, 1, $2, $3, $4)""",
                owner, peer, n, base.replace(hour=hour))


def test_ночь_узнаётся_по_входящим_и_только_своим():
    async def body(pool):
        await _seed(pool, ME, 900, 10)           # Владивосток
        await _seed(pool, OTHER, 901, 0)         # чужой владелец
        await _seed(pool, ME, 902, 0, days_ago=peer_night.WINDOW_DAYS + 30)
        at = dt.datetime(2031, 3, 10, 16, 0, tzinfo=dt.timezone.utc)   # 2 ночи в +10
        got = await peer_night.night_for(pool, ME, [900, 901, 902], now=at)
        assert got == {900: True}, (
            "чужие входящие и сообщения старше окна в ответ попадать не должны")
        day = dt.datetime(2031, 3, 10, 2, 0, tzinfo=dt.timezone.utc)   # полдень в +10
        assert await peer_night.night_for(pool, ME, [900], now=day) == {900: False}
    _run(_with_db(body))


def test_о_тех_кто_ничего_не_писал_запрос_молчит():
    async def body(pool):
        assert await peer_night.night_for(pool, ME, [1, 2, 3]) == {}
    _run(_with_db(body))


def test_часы_подписчика_бота_тоже_дают_пояс():
    """Человек писал не аккаунту флота, а боту владельца: его часы уже
    посчитаны, и выбрасывать их значило бы не знать времени половины людей."""
    async def body(pool):
        await pool.execute("INSERT INTO managed_bots(bot_id, added_by) VALUES(10, $1)", ME)
        await pool.execute("INSERT INTO managed_bots(bot_id, added_by) VALUES(11, $1)", OTHER)
        for hour in range(24):
            if (hour + 10) % 24 < 6:      # Владивосток: молчит с полуночи до шести
                continue
            await pool.execute(
                """INSERT INTO bot_user_hours(bot_id, user_id, hour, n)
                   VALUES(10, 900, $1, 3)""", hour)
            # У чужого бота тот же человек «живёт» в другом поясе: эти часы
            # в ответ владельцу попадать не должны.
            await pool.execute(
                """INSERT INTO bot_user_hours(bot_id, user_id, hour, n)
                   VALUES(11, 901, $1, 3)""", hour)
        at = dt.datetime(2031, 3, 10, 16, 0, tzinfo=dt.timezone.utc)   # 2 ночи в +10
        got = await peer_night.night_for(pool, ME, [900, 901], now=at)
        assert got == {900: True}, "чужих подписчиков в ответе быть не должно"
    _run(_with_db(body))
