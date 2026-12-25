"""Delivery details supplied by a gift recipient never belong in a shared notice."""
import json
from contextlib import asynccontextmanager

import pytest
from services import bot_api, notify_topics, sales_contact, sales_desk, sales_gift
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

PRIVATE = "SYNTHETIC_PRIVATE_ADDRESS_AND_TIME"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["group", "dm"])
async def test_gift_delivery_receipt_keeps_address_in_order_only(monkeypatch, mode):
    owner, buyer, recipient = 42, 11, 12
    addresses, bot_messages, notices = [], [], []

    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield self

        @asynccontextmanager
        async def transaction(self):
            yield

        async def fetchval(self, sql, *args):
            assert "FOR UPDATE" in sql and args == (7,)
            return 7

        async def fetch(self, sql, *args):
            assert args == (7, recipient, sales_gift.TTL_DAYS)
            return [{"token": "fixture", "order_id": 9, "contact": {},
                     "customer_chat_id": buyer, "status": "new", "owner_id": owner}]

        async def execute(self, sql, *args):
            if "UPDATE bot_sales_orders" in sql:
                addresses.append(json.loads(args[1])["address"])
            return "UPDATE 1"

    async def settings(pool, uid):
        assert uid == owner
        return {"mode": mode, "group_chat_id": -10001, "per_project": False}

    async def thread(*args):
        return 3

    async def message(http, token, uid, text, **kwargs):
        bot_messages.append((uid, text))
        return True

    async def call(http, token, method, **params):
        assert method == "sendMessage"
        notices.append((params["chat_id"], params["text"]))
        return {"ok": True, "result": {"message_id": 1}}

    monkeypatch.setattr(sales_contact, "plausible_address", lambda _: True)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "synthetic")
    monkeypatch.setattr(notify_topics, "load_settings", settings)
    monkeypatch.setattr(notify_topics, "ensure_thread", thread)
    monkeypatch.setattr(bot_api, "send_message", message)
    monkeypatch.setattr(bot_api, "_call", call)
    assert await sales_gift.on_message(Pool(), None, "synthetic", 7, recipient, PRIVATE)
    assert addresses == [PRIVATE]
    assert [uid for uid, _ in bot_messages] == [recipient, buyer]
    assert len(notices) == 1 and notices[0][0] == owner
    assert all(PRIVATE not in text for _, text in bot_messages + notices)


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", ["accepted", "failed", "no-token"])
async def test_real_saved_gift_contact_has_no_address_in_notification(monkeypatch, migrated_local_dsn, receipt):
    import asyncpg
    owner, buyer, recipient = 74001, 74002, 74003
    notices, sent = [], []

    async def settings(pool, uid):
        assert uid == owner
        return {"mode": "group", "group_chat_id": -10001, "per_project": False}

    async def thread(*args):
        raise AssertionError("private notice must not create a group thread")

    async def message(http, token, uid, text, **kwargs):
        sent.append((uid, text))
        return True

    async def call(http, token, method, **params):
        notices.append((method, params["chat_id"], params["text"]))
        if receipt == "accepted":
            return {"ok": True, "result": {"message_id": 1}}
        return {"ok": False, "description": "synthetic unavailable"}

    monkeypatch.setattr(sales_contact, "plausible_address", lambda _: True)
    monkeypatch.setattr(sales_desk, "_main_token", lambda: "" if receipt == "no-token" else "synthetic")
    monkeypatch.setattr(notify_topics, "load_settings", settings)
    monkeypatch.setattr(notify_topics, "ensure_thread", thread)
    monkeypatch.setattr(bot_api, "send_message", message)
    monkeypatch.setattr(bot_api, "_call", call)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        await pool.execute("INSERT INTO managed_bots(token,bot_id,added_by) VALUES('synthetic-gift',7,$1)", owner)
        oid = await pool.fetchval(
            "INSERT INTO bot_sales_orders(owner_id,bot_id,customer_chat_id,status,contact) "
            "VALUES ($1,7,$2,'new','{}'::jsonb) RETURNING id", owner, buyer)
        await pool.execute(
            "INSERT INTO sales_gift_claims(token,order_id,bot_id,recipient_id,claimed_at) "
            "VALUES ('fixture',$1,7,$2,now())", oid, recipient)
        assert await sales_gift.on_message(pool, None, "synthetic", 7, recipient, PRIVATE)
        row = await pool.fetchrow("SELECT contact,status FROM bot_sales_orders WHERE id=$1 AND owner_id=$2", oid, owner)
        assert json.loads(row["contact"])["address"] == PRIVATE
        assert row["status"] == "confirmed"
        assert await pool.fetchval("SELECT done_at IS NOT NULL FROM sales_gift_claims WHERE token='fixture'")
    assert [uid for uid, _ in sent] == [recipient, buyer]
    assert all(PRIVATE not in text for _, text in sent)
    if receipt == "no-token":
        assert notices == []
    else:
        assert notices and all(method == "sendMessage" and uid == owner and PRIVATE not in text
                               for method, uid, text in notices)
