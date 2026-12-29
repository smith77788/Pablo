"""Кнопка под напоминанием меняет настоящую строку — и только свою.

Проверка на живой базе, потому что весь смысл в SQL: перенос должен взвести
напоминание заново (обход забирает строки по `reminder_sent_at <
next_reminder_at`), снятие — убрать срок вместе с текстом, а чужая строка не
должна шевельнуться от чужой кнопки. На заглушке это не проверить: там
сравнивается текст запроса, а не его действие.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import crm_reminder_actions as A
from services import crm_reminders as R

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = [
    """CREATE TABLE unified_contacts(id uuid PRIMARY KEY, owner_id bigint NOT NULL,
           display_name text, first_name text, last_name text, username text)""",
    """CREATE TABLE contact_crm(id serial PRIMARY KEY, owner_id bigint NOT NULL,
           contact_id uuid NOT NULL, stage text, next_reminder_at timestamptz,
           next_reminder_text text, reminder_sent_at timestamptz,
           updated_at timestamptz DEFAULT now())""",
    """CREATE TABLE crm_deals(id serial PRIMARY KEY, owner_id bigint NOT NULL,
           title text NOT NULL, contact text, stage text NOT NULL DEFAULT 'lead',
           value numeric(14,2) DEFAULT 0, currency text,
           next_reminder_at timestamptz, next_reminder_text text,
           reminder_sent_at timestamptz,
           created_at timestamptz NOT NULL DEFAULT now(),
           updated_at timestamptz NOT NULL DEFAULT now())""",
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
    name = "remact_" + uuid.uuid4().hex[:10]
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


def test_перенос_взводит_напоминание_заново():
    async def body(pool):
        did = await pool.fetchval(
            "INSERT INTO crm_deals(owner_id, title, next_reminder_at, "
            "next_reminder_text, reminder_sent_at) "
            "VALUES($1,'Поставка труб', NOW() - INTERVAL '1 hour', 'перезвонить', NOW()) "
            "RETURNING id", ME)
        # До переноса обход эту строку уже отправил и больше не возьмёт.
        assert not await pool.fetch(R._CLAIM_DEALS_SQL)

        due = await A.snooze(pool, ME, "d", did, 1)
        assert due is not None, "перенос не нашёл свою же строку"
        row = await pool.fetchrow(
            "SELECT next_reminder_at, reminder_sent_at, next_reminder_text "
            "FROM crm_deals WHERE id=$1", did)
        assert row["next_reminder_at"] > row["reminder_sent_at"], (
            "срок не стал позже отправки — обход не возьмёт строку снова")
        assert row["next_reminder_text"] == "перезвонить", (
            "перенос не должен стирать текст напоминания")
        # Ровно то же условие, по которому строку заберёт обход в свой срок.
        assert await pool.fetchval(
            "SELECT COUNT(*) FROM crm_deals WHERE id=$1 AND next_reminder_at IS NOT NULL "
            "AND (reminder_sent_at IS NULL OR reminder_sent_at < next_reminder_at)",
            did) == 1

    _run(_with_db(body))


def test_снятие_убирает_срок_и_текст():
    async def body(pool):
        cid = uuid.uuid4()
        await pool.execute(
            "INSERT INTO unified_contacts(id, owner_id, display_name) VALUES($1,$2,'Анна')",
            cid, ME)
        rid = await pool.fetchval(
            "INSERT INTO contact_crm(owner_id, contact_id, stage, next_reminder_at, "
            "next_reminder_text) VALUES($1,$2,'lead', NOW(), 'написать') RETURNING id",
            ME, cid)
        assert await A.clear(pool, ME, "c", rid) is True
        row = await pool.fetchrow(
            "SELECT next_reminder_at, next_reminder_text FROM contact_crm WHERE id=$1", rid)
        assert row["next_reminder_at"] is None and row["next_reminder_text"] is None
        # Второе нажатие по тому же напоминанию уже ничего не меняет.
        assert await A.clear(pool, ME, "c", rid) is False

    _run(_with_db(body))


def test_чужая_кнопка_чужую_строку_не_трогает():
    async def body(pool):
        did = await pool.fetchval(
            "INSERT INTO crm_deals(owner_id, title, next_reminder_at) "
            "VALUES($1,'Чужая', NOW()) RETURNING id", OTHER)
        before = await pool.fetchval(
            "SELECT next_reminder_at FROM crm_deals WHERE id=$1", did)
        assert await A.snooze(pool, ME, "d", did, 1) is None
        assert await A.clear(pool, ME, "d", did) is False
        assert await pool.fetchval(
            "SELECT next_reminder_at FROM crm_deals WHERE id=$1", did) == before

    _run(_with_db(body))
