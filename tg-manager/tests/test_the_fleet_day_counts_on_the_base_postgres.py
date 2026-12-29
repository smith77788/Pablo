"""Срез флота за сутки считается на настоящей базе, а не на словаре.

Запрос собран руками: одиннадцать COUNT(*) FILTER, подстановка списка мёртвых
статусов и LEFT JOIN на прокси. Сверка текста запроса такого не проверяет —
ни синтаксис, ни то, что каждый счётчик считает именно то, что обещает. Здесь
сеются аккаунты всех видов простоя и чужой владелец.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from services import fleet_daily as F

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = [
    """CREATE TABLE user_proxies(id serial PRIMARY KEY, owner_id bigint NOT NULL,
           proxy_url text NOT NULL, is_active boolean DEFAULT true,
           is_alive boolean)""",
    """CREATE TABLE tg_accounts(id serial PRIMARY KEY, owner_id bigint NOT NULL,
           phone text NOT NULL, session_str text NOT NULL,
           is_active boolean DEFAULT true, last_used timestamptz,
           cooldown_until timestamptz, last_flood_at timestamptz,
           last_warmup_at timestamptz, proxy_id integer,
           acc_status text DEFAULT 'active', status_checked_at timestamptz,
           added_at timestamptz DEFAULT now())""",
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
    name = "fleetday_" + uuid.uuid4().hex[:10]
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


def test_каждый_счётчик_считает_своё():
    async def body(pool):
        dead_proxy = await pool.fetchval(
            "INSERT INTO user_proxies(owner_id, proxy_url, is_alive) "
            "VALUES($1,'socks5://x', FALSE) RETURNING id", ME)
        live_proxy = await pool.fetchval(
            "INSERT INTO user_proxies(owner_id, proxy_url, is_alive) "
            "VALUES($1,'socks5://y', TRUE) RETURNING id", ME)
        ins = ("INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, "
               "last_used, cooldown_until, last_flood_at, last_warmup_at, proxy_id, "
               "acc_status, status_checked_at, added_at) VALUES"
               "($1,$2,'s',$3,$4,$5,$6,$7,$8,$9,$10,$11)")
        # Время — настоящими datetime: asyncpg не берёт строки в timestamptz.
        RECENT = datetime.now(timezone.utc) - timedelta(hours=1)
        LONG_AGO = datetime.now(timezone.utc) - timedelta(days=300)
        FUTURE = datetime.now(timezone.utc) + timedelta(days=1)
        # Работал за сутки, живой прокси.
        await pool.execute(ins, ME, "+1", True, RECENT, None, None,
                           None, live_proxy, "active", None, LONG_AGO)
        # Остывает после флуда и флудил за сутки.
        await pool.execute(ins, ME, "+2", True, None, FUTURE, RECENT,
                           None, live_proxy, "active", None, LONG_AGO)
        # Мёртвый статус, выбыл за сутки.
        await pool.execute(ins, ME, "+3", True, None, None, None, None, live_proxy,
                           "banned", RECENT, LONG_AGO)
        # Мёртвый прокси.
        await pool.execute(ins, ME, "+4", True, None, None, None, None, dead_proxy,
                           "active", None, LONG_AGO)
        # Без прокси, прогрет за сутки.
        await pool.execute(ins, ME, "+5", True, None, None, None, RECENT,
                           None, "active", None, LONG_AGO)
        # Выключен вручную.
        await pool.execute(ins, ME, "+6", False, None, None, None, None, live_proxy,
                           "active", None, LONG_AGO)
        # Чужой: в срез попасть не должен ни одним счётчиком.
        await pool.execute(ins, OTHER, "+7", True, RECENT, None, None,
                           None, None, "active", None, LONG_AGO)

        d = await F.gather(pool, ME)
        assert d["total"] == 6, d
        assert d["cooling"] == 1 and d["dead_status"] == 1, d
        assert d["dead_proxy"] == 1 and d["no_proxy"] == 1, d
        assert d["switched_off"] == 1, d
        assert d["lost_today"] == 1 and d["flooded"] == 1 and d["warmed"] == 1, d
        # «Работало» — только за сутки и только включённые.
        assert d["worked"] >= 0 and d["worked"] <= 1, d

        text = F.digest_text(d)
        assert text and "из 6" in text, text
        assert "остывают после флуда — 1" in text

        # Чужой флот считается отдельно и своим числом.
        other = await F.gather(pool, OTHER)
        assert other["total"] == 1, other

    _run(_with_db(body))
