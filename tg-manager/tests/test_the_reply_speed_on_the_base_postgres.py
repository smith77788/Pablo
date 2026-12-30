"""Время первого ответа — на настоящей базе.

Запрос сводит два источника исходящих и отделяет обращение от продолжения
разговора оконной функцией. Сверка текста запроса не проверяет ни синтаксиса,
ни того, что продолжение не считается новым обращением.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import reply_speed as rs

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = """
CREATE TABLE vault_messages (
    id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, chat_id BIGINT NOT NULL,
    msg_id BIGINT NOT NULL DEFAULT 1, direction TEXT NOT NULL DEFAULT 'in',
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    msg_date TIMESTAMPTZ, created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE managed_bots (
    bot_id BIGINT PRIMARY KEY, added_by BIGINT NOT NULL, username TEXT);
CREATE TABLE relay_sessions (
    id BIGSERIAL PRIMARY KEY, bot_id BIGINT NOT NULL, user_id BIGINT NOT NULL);
CREATE TABLE relay_messages (
    id BIGSERIAL PRIMARY KEY, session_id BIGINT NOT NULL, direction TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL DEFAULT now());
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
    name = "speed_" + uuid.uuid4().hex[:10]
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


async def _vault(pool, owner, chat, direction, minutes_ago, deleted=False):
    await pool.execute(
        "INSERT INTO vault_messages(owner_id, chat_id, direction, is_deleted, msg_date) "
        "VALUES($1,$2,$3,$4, now() - ($5::int * interval '1 minute'))",
        owner, chat, direction, deleted, minutes_ago)


async def _relay(pool, session, direction, minutes_ago):
    await pool.execute(
        "INSERT INTO relay_messages(session_id, direction, created_at) "
        "VALUES($1,$2, now() - ($3::int * interval '1 minute'))",
        session, direction, minutes_ago)


def test_считает_первый_ответ_и_не_считает_продолжение():
    async def body(pool):
        # Пять обращений в Хранилище: ответ через 10 минут каждый раз.
        for i in range(5):
            base = 1000 + i * 100
            await _vault(pool, ME, 10 + i, "in", base)
            await _vault(pool, ME, 10 + i, "out", base - 10)
            # Продолжение разговора через пару минут — это НЕ новое обращение.
            await _vault(pool, ME, 10 + i, "in", base - 12)
            await _vault(pool, ME, 10 + i, "out", base - 40)
        got = await rs.measure(pool, ME)
        assert got["cases"] == 5, got
        assert got["median_minutes"] == 10.0

        # Чужая переписка в наш счёт не идёт.
        for i in range(5):
            await _vault(pool, OTHER, 90 + i, "in", 500)
        assert (await rs.measure(pool, ME))["cases"] == 5
    _run(_with_db(body))


def test_релей_бота_считается_а_удалённое_из_хранилища_нет():
    async def body(pool):
        await pool.execute("INSERT INTO managed_bots(bot_id, added_by) VALUES(1,$1)", ME)
        for i in range(5):
            sid = await pool.fetchval(
                "INSERT INTO relay_sessions(bot_id, user_id) VALUES(1,$1) RETURNING id",
                2000 + i)
            await _relay(pool, sid, "in", 300)
            await _relay(pool, sid, "out", 270)      # ответ через 30 минут
        got = await rs.measure(pool, ME)
        assert got["cases"] == 5 and got["median_minutes"] == 30.0

        # Удалённое сообщение Хранилища в расчёт не входит: разговора нет.
        await _vault(pool, ME, 777, "in", 200, deleted=True)
        assert (await rs.measure(pool, ME))["cases"] == 5
    _run(_with_db(body))


def test_обращение_без_ответа_считается_отдельно():
    async def body(pool):
        for i in range(5):
            await _vault(pool, ME, 10 + i, "in", 600)
            await _vault(pool, ME, 10 + i, "out", 590)
        for i in range(3):
            await _vault(pool, ME, 50 + i, "in", 400)   # ответа нет вовсе
        got = await rs.measure(pool, ME)
        assert got["cases"] == 5 and got["unanswered"] == 3
    _run(_with_db(body))


def test_observed_at_distinguishes_current_waiting_overdue_and_late():
    async def body(pool):
        for i in range(5):
            await _vault(pool, ME, 10 + i, "in", 600)
            await _vault(pool, ME, 10 + i, "out", 590)
        await _vault(pool, ME, 50, "in", 30)
        await _vault(pool, ME, 51, "in", 5000)
        await _vault(pool, ME, 52, "in", 5000)
        await _vault(pool, ME, 52, "out", 10)
        await _vault(pool, OTHER, 53, "in", 5000)
        await _vault(pool, ME, 54, "in", -5000)  # impossible future clock
        got = await rs.measure(pool, ME)
        assert got["cases"] == 5 and got["median_minutes"] == 10.0
        assert got["unanswered"] == 4
        assert got["waiting_within_limit"] == 1
        assert got["waiting_overdue"] == 1
        assert got["late_answered"] == 1
        assert got["waiting_age_unknown"] == 1
    _run(_with_db(body))


def test_window_boundary_is_not_a_new_request_in_either_source():
    async def body(pool):
        cutoff = rs.WINDOW_DAYS * 24 * 60
        for i in range(5):
            await _vault(pool, ME, 10 + i, "in", 600)
            await _vault(pool, ME, 10 + i, "out", 590)
        # 30 minutes since the previous message, although that previous
        # message is just outside the 14-day measurement window.
        await _vault(pool, ME, 50, "out", cutoff + 10)
        await _vault(pool, ME, 50, "in", cutoff - 20)
        await _vault(pool, ME, 50, "out", cutoff - 30)
        # An actual new request after a gap >60 minutes must still count.
        await _vault(pool, ME, 51, "out", cutoff + 90)
        await _vault(pool, ME, 51, "in", cutoff - 20)
        await _vault(pool, ME, 51, "out", cutoff - 30)
        await pool.execute("INSERT INTO managed_bots(bot_id, added_by) VALUES(1,$1)", ME)
        for user, previous in ((70, cutoff + 10), (71, cutoff + 90)):
            sid = await pool.fetchval(
                "INSERT INTO relay_sessions(bot_id, user_id) VALUES(1,$1) RETURNING id", user)
            await _relay(pool, sid, "out", previous)
            await _relay(pool, sid, "in", cutoff - 20)
            await _relay(pool, sid, "out", cutoff - 30)
        got = await rs.measure(pool, ME)
        assert got["cases"] == 7, got
        assert got["median_minutes"] == 10.0
    _run(_with_db(body))
