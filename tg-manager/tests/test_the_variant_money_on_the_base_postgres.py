"""Деньги по вариантам текста — на настоящей базе.

Запрос сводит журнал отправок с заказами по окну атрибуции и статусу оплаты.
Сверка текста запроса не проверяет ни синтаксиса, ни того, что чужие заказы и
покупки ДО рассылки в отчёт не попадают.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from services import campaign_money as cm

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")

ME, OTHER = 7412345678, 555

_SCHEMA = """
CREATE TABLE dm_campaigns (
    id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, name TEXT);
CREATE TABLE dm_campaign_log (
    id BIGSERIAL PRIMARY KEY, campaign_id BIGINT NOT NULL, account_id BIGINT,
    tg_user_id BIGINT NOT NULL, status TEXT DEFAULT 'sent', variant SMALLINT,
    sent_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE bot_sales_orders (
    id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, bot_id BIGINT NOT NULL DEFAULT 1,
    customer_chat_id BIGINT NOT NULL, total_cents BIGINT NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'RUB', status TEXT NOT NULL DEFAULT 'new',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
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
    name = "cmoney_" + uuid.uuid4().hex[:10]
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


async def _sent(pool, cid, user, variant, days_ago=5):
    await pool.execute(
        "INSERT INTO dm_campaign_log(campaign_id, tg_user_id, status, variant, sent_at) "
        "VALUES($1,$2,'sent',$3, now() - ($4::int * interval '1 day'))",
        cid, user, variant, days_ago)


async def _order(pool, owner, user, cents, days_ago=1, status="done", currency="RUB"):
    await pool.execute(
        "INSERT INTO bot_sales_orders(owner_id, customer_chat_id, total_cents, "
        "currency, status, created_at) "
        "VALUES($1,$2,$3,$4,$5, now() - ($6::int * interval '1 day'))",
        owner, user, cents, currency, status, days_ago)


def test_покупка_засчитывается_варианту_который_написал_первым():
    async def body(pool):
        cid = await pool.fetchval(
            "INSERT INTO dm_campaigns(owner_id,name) VALUES($1,'Зимняя') RETURNING id", ME)
        await _sent(pool, cid, 100, 0)
        await _sent(pool, cid, 200, 1)
        await _sent(pool, cid, 300, 1)
        await _order(pool, ME, 100, 30000)              # вариант A
        await _order(pool, ME, 200, 150000)             # вариант B
        await _order(pool, ME, 200, 50000, currency="EUR")
        await _order(pool, ME, 300, 70000, status="new")        # не оплачен
        await _order(pool, ME, 300, 90000, days_ago=9)          # ДО рассылки
        await _order(pool, OTHER, 200, 999999)                  # чужой заказ

        got = await cm.by_variant(pool, ME, cid)
        a = [x for x in got if x["variant"] == 0][0]
        b = [x for x in got if x["variant"] == 1][0]
        assert a["buyers"] == 1 and a["revenue"] == [
            {"currency": "RUB", "total_cents": 30000}]
        assert b["buyers"] == 1, "второй покупатель не оплатил, третий купил до рассылки"
        assert b["revenue"] == [{"currency": "EUR", "total_cents": 50000},
                                {"currency": "RUB", "total_cents": 150000}], (
            "валюты не складываются между собой")
        assert "вариант" in cm.verdict(got)
    _run(_with_db(body))


def test_кампания_без_покупок_отдаёт_пусто():
    async def body(pool):
        cid = await pool.fetchval(
            "INSERT INTO dm_campaigns(owner_id,name) VALUES($1,'Пустая') RETURNING id", ME)
        await _sent(pool, cid, 1, 0)
        assert await cm.by_variant(pool, ME, cid) == []
        # Чужую кампанию не читаем даже при совпадении номера.
        alien = await pool.fetchval(
            "INSERT INTO dm_campaigns(owner_id,name) VALUES($1,'Чужая') RETURNING id", OTHER)
        await _sent(pool, alien, 2, 0)
        await _order(pool, OTHER, 2, 500000)
        assert await cm.by_variant(pool, ME, alien) == []
    _run(_with_db(body))
