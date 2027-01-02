"""Заказы покупателя в переписке — на НАСТОЯЩЕМ Postgres.

Чистые функции проверены без базы; здесь проверяется сам запрос: сшивка по
номеру собеседника, отсев чужого владельца и отменённых заказов, разные
валюты. Нужен INFRAGRAM_TEST_DSN, как у остальных postgres-тестов.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

_OWNER, _OTHER = 990_557_101, 990_557_102
_PEER, _STRANGER = 777_000_101, 777_000_102


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _pool():
    import asyncpg
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    await pool.execute(
        "DELETE FROM bot_sales_orders WHERE owner_id = ANY($1::bigint[])",
        [_OWNER, _OTHER])
    return pool


async def _order(pool, owner, chat, *, cents, currency="RUB", paid=False,
                 invoiced_days=None, status="new"):
    await pool.execute(
        "INSERT INTO bot_sales_orders(owner_id, bot_id, customer_chat_id, status, "
        " total_cents, currency, paid_at, invoice_sent_at) "
        "VALUES ($1, 1, $2, $3, $4, $5, "
        "  CASE WHEN $6 THEN NOW() ELSE NULL END, "
        "  CASE WHEN $7::int IS NULL THEN NULL "
        "       ELSE NOW() - ($7 * INTERVAL '1 day') END)",
        owner, chat, status, cents, currency, paid, invoiced_days)


def test_запрос_берёт_только_своего_покупателя_и_считает_по_валютам():
    from services import customer_orders as co

    async def body():
        pool = await _pool()
        try:
            await _order(pool, _OWNER, _PEER, cents=450000, paid=True,
                         status="paid")
            await _order(pool, _OWNER, _PEER, cents=5000, currency="USD",
                         paid=True, status="paid")
            await _order(pool, _OWNER, _PEER, cents=120000, invoiced_days=9)
            # Чужой владелец, чужой собеседник и отменённый заказ — мимо.
            await _order(pool, _OTHER, _PEER, cents=999000, paid=True,
                         status="paid")
            await _order(pool, _OWNER, _STRANGER, cents=888000, paid=True,
                         status="paid")
            await _order(pool, _OWNER, _PEER, cents=777000, invoiced_days=30,
                         status="cancelled")

            d = await co.for_peer(pool, _OWNER, _PEER)
            assert d is not None, "заказы покупателя должны найтись"
            assert d["paid_n"] == 2, d
            assert d["waiting_n"] == 1, d
            assert {m["currency"]: m["total_cents"] for m in d["paid_money"]} == {
                "RUB": 450000, "USD": 5000}
            assert d["waiting_money"] == [{"currency": "RUB",
                                           "total_cents": 120000}]
            note = co.note(d)
            assert "4 500 RUB" in note and "1 200 RUB" in note
            assert "777" not in note and "888" not in note and "999" not in note
            assert co.overdue(d) is True, "счёт ждёт девятый день"
            # Номер заказа для напоминания — именно самого старого счёта.
            oldest = await pool.fetchval(
                "SELECT id FROM bot_sales_orders WHERE owner_id=$1 "
                "AND customer_chat_id=$2 AND paid_at IS NULL "
                "AND invoice_sent_at IS NOT NULL AND status <> 'cancelled' "
                "ORDER BY invoice_sent_at ASC LIMIT 1", _OWNER, _PEER)
            assert d["waiting_order_id"] == int(oldest), d

            # У того, кто ничего не покупал, строки нет вовсе.
            assert await co.for_peer(pool, _OWNER, 777_000_999) is None
        finally:
            await pool.execute(
                "DELETE FROM bot_sales_orders WHERE owner_id = ANY($1::bigint[])",
                [_OWNER, _OTHER])
            await pool.close()

    _run(body())


def test_свежий_счёт_виден_но_не_кричит():
    from services import customer_orders as co

    async def body():
        pool = await _pool()
        try:
            await _order(pool, _OWNER, _PEER, cents=30000, invoiced_days=0)
            d = await co.for_peer(pool, _OWNER, _PEER)
            assert d["waiting_n"] == 1
            assert co.overdue(d) is False, "счёт сегодняшний — это нормальный ход сделки"
            assert "ждёт оплаты: 1" in co.note(d)
        finally:
            await pool.execute(
                "DELETE FROM bot_sales_orders WHERE owner_id = ANY($1::bigint[])",
                [_OWNER, _OTHER])
            await pool.close()

    _run(body())


def test_пачка_по_многим_покупателям_не_путает_людей():
    from services import customer_orders as co

    async def body():
        pool = await _pool()
        try:
            await _order(pool, _OWNER, _PEER, cents=100000, paid=True,
                         status="paid")
            await _order(pool, _OWNER, _STRANGER, cents=70000, invoiced_days=12)
            await _order(pool, _OTHER, _PEER, cents=999000, paid=True,
                         status="paid")
            got = await co.for_peers(pool, _OWNER, [_PEER, _STRANGER, 777_000_999])
            assert set(got) == {_PEER, _STRANGER}, got
            assert got[_PEER]["paid_n"] == 1 and got[_PEER]["waiting_n"] == 0
            assert got[_STRANGER]["waiting_n"] == 1
            assert got[_PEER]["paid_money"] == [{"currency": "RUB",
                                                 "total_cents": 100000}]
        finally:
            await pool.execute(
                "DELETE FROM bot_sales_orders WHERE owner_id = ANY($1::bigint[])",
                [_OWNER, _OTHER])
            await pool.close()

    _run(body())
