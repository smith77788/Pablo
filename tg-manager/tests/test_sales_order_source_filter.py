"""An invalid source filter must not turn a selected order slice into all orders."""
from __future__ import annotations

import asyncio
import json
import os

import pytest
from aiohttp import web
from multidict import MultiDict

from services import mini_app_api as api
from services import mini_app_sales as sales
from tests.test_the_hundred_and_first_order_is_not_lost import _Pool, _Req, UID


async def invoke(pool, pairs):
    app = web.Application()
    sales.setup_routes(app, pool)
    handler = next(r.handler for r in app.router.routes() if r.method == "GET"
                   and r.resource.get_info().get("path") == "/api/miniapp/sales/orders")
    req = _Req()
    req.query = MultiDict(pairs)
    resp = await handler(req)
    return resp.status, json.loads(resp.body)


def call(pool, monkeypatch, pairs):
    monkeypatch.setattr(api, "_get_uid", lambda _: UID)
    return asyncio.run(invoke(pool, pairs))


@pytest.mark.parametrize("value", ["", "missing", "12.5", "1_2", " ", "9223372036854775808",
                                   "-9223372036854775809"])
def test_malformed_filter_does_not_query_orders(monkeypatch, value):
    pool = _Pool(total=4)
    status, body = call(pool, monkeypatch, [("bot_id", value)])
    assert status == 400
    assert pool.queries == []
    assert "orders" not in body


@pytest.mark.parametrize("value", ["42", "-42", "0"])
def test_signed_valid_source_stays_in_every_order_query(monkeypatch, value):
    pool = _Pool(total=4)
    status, body = call(pool, monkeypatch, [("bot_id", value)])
    assert status == 200
    assert body["total"] == 4
    order_queries = [(sql, args) for sql, args in pool.queries if "bot_sales_orders" in sql]
    assert len(order_queries) == 4
    assert all("owner_id=$1" in sql and "bot_id=$2" in sql
               and args[:2] == (UID, int(value)) for sql, args in order_queries)


def test_absent_source_is_explicit_owner_wide_slice(monkeypatch):
    pool = _Pool(total=4)
    status, body = call(pool, monkeypatch, [])
    assert status == 200 and body["total"] == 4
    assert all("owner_id=$1" in sql and "bot_id=$2" not in sql
               for sql, _ in pool.queries if "bot_sales_orders" in sql)


@pytest.mark.parametrize("first,second", [("", "42"), ("42", ""), ("42", "43"),
                                          ("42", "42"), ("42", "-42")])
def test_conflicting_repeated_source_does_not_query_orders(monkeypatch, first, second):
    pool = _Pool(total=4)
    status, body = call(pool, monkeypatch, [("bot_id", first), ("bot_id", second)])
    assert status == 400
    assert pool.queries == []
    assert "orders" not in body


@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="нужен тестовый Postgres")
def test_actual_source_slice_has_only_owned_orders_and_matching_totals(monkeypatch):
    import asyncpg

    monkeypatch.setattr(api, "_get_uid", lambda _: UID)

    async def run():
        con = await asyncpg.connect(os.environ["INFRAGRAM_TEST_DSN"])
        try:
            async with con.transaction():
                # Isolated temporary copies of the migrated test schema; no shared
                # rows or sequences are changed, and every synthetic id is explicit.
                await con.execute("CREATE TEMP TABLE bot_sales_orders "
                                  "(LIKE public.bot_sales_orders INCLUDING DEFAULTS) ON COMMIT DROP")
                await con.execute("CREATE TEMP TABLE notification_dedup "
                                  "(LIKE public.notification_dedup INCLUDING DEFAULTS) ON COMMIT DROP")
                await con.executemany(
                    "INSERT INTO bot_sales_orders(id, owner_id, bot_id, customer_chat_id, "
                    "total_cents, currency, status) VALUES($1,$2,$3,$4,$5,'USD',$6)",
                    [(1, UID, 42, 1, 100, "new"),
                     (2, UID, -42, 2, 200, "confirmed"),
                     (3, UID + 1, 42, 3, 999, "new")])
                for source, oid, cents, state in [("42", 1, 100, "new"),
                                                  ("-42", 2, 200, "confirmed")]:
                    status, body = await invoke(con, [("bot_id", source)])
                    assert status == 200
                    assert [o["id"] for o in body["orders"]] == [oid]
                    assert body["total"] == 1 and body["status_counts"] == {state: 1}
                    assert body["sums"] == [{"currency": "USD", "orders": 1, "cents": cents}]
                    assert body["page"]["has_more"] is False
                status, body = await invoke(con, [])
                assert status == 200 and body["total"] == 2
                assert {o["id"] for o in body["orders"]} == {1, 2}
                assert body["sums"] == [{"currency": "USD", "orders": 2, "cents": 300}]
                status, body = await invoke(con, [("bot_id", "42"), ("bot_id", "-42")])
                assert status == 400 and "orders" not in body
        finally:
            await con.close()

    asyncio.run(run())
