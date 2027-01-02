"""Only an owner's order may be selected for their dialog."""
import asyncio
import os
from datetime import datetime, timezone

import pytest

from services import bot_sales_persona as bsp

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="изолированный PostgreSQL")


@pytest.mark.parametrize("case", ["own_older", "foreign_only", "own_paid", "own_cancelled"])
def test_open_order_for_dialog_owner(case):
    import asyncpg

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            # Exact current columns/defaults; temporary copies keep every
            # synthetic order and sequence separate from other test workers.
            await conn.execute("""
                CREATE TEMP TABLE bot_sales_orders (LIKE public.bot_sales_orders INCLUDING ALL);
                CREATE TEMP TABLE bot_sales_personas (LIKE public.bot_sales_personas INCLUDING ALL);
                CREATE TEMP SEQUENCE fixture_order_id START 1000;
                ALTER TABLE bot_sales_orders ALTER COLUMN id SET DEFAULT nextval('fixture_order_id');
                INSERT INTO bot_sales_personas(id,owner_id,name,currency)
                VALUES(501,22,'fixture own persona','UAH');
                INSERT INTO bot_sales_orders(id,owner_id,bot_id,customer_chat_id,customer_name,
                    total_cents,contact,created_at)
                VALUES(101,11,7001,9001,'foreign fixture',98765,'{"marker":"foreign"}',
                    '2026-12-31T00:00:00Z')
            """)
            if case != "foreign_only":
                await conn.execute("""
                    INSERT INTO bot_sales_orders(id,owner_id,bot_id,customer_chat_id,customer_name,
                        status,paid_at,created_at)
                    VALUES(102,22,7001,9001,'own fixture',$1,$2,'2026-12-30T00:00:00Z')
                """, "cancelled" if case == "own_cancelled" else "confirmed",
                    datetime(2026, 12, 30, tzinfo=timezone.utc)
                    if case == "own_paid" else None)
            row = await bsp.open_order_for_dialog(conn, 22, 7001, 501, 9001,
                                                  customer_name="own new fixture")
            assert row["owner_id"] == 22
            assert row["id"] != 101 and row["customer_name"] != "foreign fixture"
            if case == "own_older":
                assert row["id"] == 102
            else:
                assert row["id"] >= 1000 and row["status"] == "new"
                assert row["currency"] == "UAH" and row["persona_id"] == 501
            # Same owner reopening must reuse their own newest unpaid order,
            # without reading/mutating the previous owner's record.
            again = await bsp.open_order_for_dialog(conn,22,7001,501,9001)
            assert again["id"] == row["id"]
            other = await conn.fetchrow("SELECT owner_id,total_cents,customer_name FROM bot_sales_orders WHERE id=101")
            assert tuple(other.values()) == (11,98765,"foreign fixture")
        finally:
            await conn.close()
    asyncio.run(run())


@pytest.mark.parametrize("foreign_status", ["done", "confirmed"])
def test_repeat_never_inherits_other_owner_contact(monkeypatch, foreign_status):
    import asyncpg
    import json
    from unittest.mock import AsyncMock
    from services import sales_shop

    # Only the catalog result is synthetic; order reads/writes use actual SQL
    # against a disposable connection with exact current table structure.
    monkeypatch.setattr(sales_shop, "goods", AsyncMock(return_value=[
        {"name": "Fixture product", "price_cents": 200, "in_stock": True}
    ]))

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("""
                CREATE TEMP TABLE bot_sales_orders (LIKE public.bot_sales_orders INCLUDING ALL);
                CREATE TEMP TABLE bot_sales_personas (LIKE public.bot_sales_personas INCLUDING ALL);
                CREATE TEMP SEQUENCE fixture_repeat_id START 1000;
                ALTER TABLE bot_sales_orders ALTER COLUMN id SET DEFAULT nextval('fixture_repeat_id');
                INSERT INTO bot_sales_personas(id,owner_id,name,currency)
                VALUES(501,22,'fixture own persona','UAH');
            """)
            await conn.execute("""
                INSERT INTO bot_sales_orders(id,owner_id,bot_id,customer_chat_id,status,items,contact,created_at)
                VALUES(102,22,7001,9001,'done','[{"name":"Fixture product","qty":1}]',
                    '{"phone":"fixture-owned","address":"fixture-owned-address"}','2026-12-30T00:00:00Z'),
                      (101,11,7001,9001,$1,'[]',
                    '{"phone":"fixture-foreign","address":"fixture-foreign-address"}','2026-12-31T00:00:00Z')
            """, foreign_status)
            result = await sales_shop.repeat(conn, {"owner_id":22,"bot_id":7001,
                "persona_id":501,"persona":{"currency":"UAH"}}, {"id":9001,"first_name":"Fixture"})
            row = await conn.fetchrow("SELECT owner_id,contact FROM bot_sales_orders WHERE id=$1", result["order_id"])
            assert row["owner_id"] == 22
            assert json.loads(row["contact"]) == {"phone":"fixture-owned","address":"fixture-owned-address"}
            foreign = await conn.fetchval("SELECT contact FROM bot_sales_orders WHERE id=101")
            assert json.loads(foreign)["phone"] == "fixture-foreign"
        finally:
            await conn.close()
    asyncio.run(run())
