"""Actual source report, disposable PostgreSQL, no Telegram or provider calls."""
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import crm_sources


@pytest.mark.asyncio
async def test_report_counts_one_buyer_across_currencies_and_keeps_link_identity():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("""
            CREATE TEMP TABLE managed_bots(bot_id BIGINT PRIMARY KEY, added_by BIGINT);
            CREATE TEMP TABLE bot_deep_links(id INTEGER PRIMARY KEY, bot_id BIGINT, name TEXT);
            CREATE TEMP TABLE deep_link_visits(link_id INTEGER, user_id BIGINT, visited_at TIMESTAMPTZ);
            CREATE TEMP TABLE bot_sales_orders(owner_id BIGINT, customer_chat_id BIGINT, status TEXT,
                                               currency TEXT, total_cents BIGINT, created_at TIMESTAMPTZ);
            INSERT INTO managed_bots VALUES(700,70),(800,80);
            INSERT INTO bot_deep_links VALUES(101,700,'Канал'),(102,700,'Канал'),
                                            (103,700,'Другая'),(201,800,'Чужая');
            INSERT INTO deep_link_visits VALUES
              (101,1,now()-interval '10 day'),(102,1,now()-interval '9 day'),
              (101,2,now()-interval '10 day'),(102,3,now()-interval '10 day'),
              (103,4,now()-interval '10 day'),(103,5,now()-interval '10 day'),
              (201,6,now()-interval '10 day'),(101,7,now()-interval '91 day'),
              (201,3,now()-interval '20 day');
            INSERT INTO bot_sales_orders VALUES
              (70,1,'done','UAH',640000,now()),(70,1,'confirmed','USD',300,now()),
              (70,1,'done','USD',200,now()),
              (70,1,'cancelled','USD',555555,now()),(70,1,'done','USD',444444,now()-interval '15 day'),
              (80,1,'done','USD',333333,now()),(70,3,'confirmed','USD',700,now()),
              (70,4,'done','USD',30,now()),(70,5,'done','USD',40,now()),
              (80,6,'done','USD',30,now()),(70,7,'done','USD',60,now());
        """)
        result = await crm_sources.report(conn, 70)
        assert [(r["name"], r["people"], r["buyers"], r["money"]) for r in result] == [
            ("Другая", 2, 2, {"USD": 70}),
            ("Канал", 2, 1, {"UAH": 640000, "USD": 500}),
            ("Канал", 1, 1, {"USD": 700}),
        ]
        assert [r["link_id"] for r in result] == [103, 101, 102]
        assert "ссылка 101" in crm_sources.line(result)
        assert "ссылка 102" in crm_sources.line(result)
        assert "Чужая" not in crm_sources.line(result)
    finally:
        await conn.close()
