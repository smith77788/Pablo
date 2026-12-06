"""Mini App marker parity against production-shaped, disposable PostgreSQL."""
import asyncio
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import asyncpg
import pytest

from services import crm_inbound_outbox as outbox, crm_inbound_worker as worker, mini_app_api
from services import mini_app_notifications as notifications, unified_inbox
from services.mini_app_auth import make_token

OWNER, OTHER = 953490883, 953490884
TITLE = "Новые входящие в CRM"
SECRET = "synthetic-feed-pg-bearer"


async def test_opted_in_feed_is_grouped_private_and_independent_of_bot(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable full-schema PostgreSQL required")
    if urlsplit(dsn).hostname not in {"127.0.0.1", "::1", "localhost"}:
        pytest.fail("use local disposable PostgreSQL")
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    clock = [datetime.now(UTC)]
    monkeypatch.setattr(outbox, "_now", lambda value: value or clock[0])
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,listener_enabled,acc_status)
            VALUES($1,'fixture-parity','synthetic',true,true,'active') RETURNING id
        """, OWNER)
        async def capture(mid, dated=None):
            return await unified_inbox.record_incoming_with_alert(
                pool, OWNER, aid, {"peer_user_id": 19}, mid, "entirely private preview", dated,
            )
        app = web.Application()
        notifications.setup_routes(app, pool)
        headers = {"Authorization": f"Bearer {make_token(OWNER, SECRET)}"}
        foreign = {"Authorization": f"Bearer {make_token(OTHER, SECRET)}"}
        bot = AsyncMock(return_value=worker.TransportReceipt.UNKNOWN)
        sender = worker.CrmInboundWorker(pool=pool, transport=bot, enabled=True)
        try:
            async with TestClient(TestServer(app)) as client:
                async def feed(auth=headers):
                    result = await client.get("/api/miniapp/notifications?pref=notify_leads", headers=auth)
                    assert result.status == 200
                    return (await result.json())["items"]
                assert await capture(1)  # not opted in
                assert await feed() == []
                assert await outbox.set_enabled(pool, owner_id=OWNER, authenticated_actor_id=OWNER, enabled=True)
                assert await unified_inbox.record_incoming(
                    pool, OWNER, aid, {"peer_user_id": 19}, 2, "raw/backfilled",
                )
                assert await capture(3, datetime.now(UTC) - timedelta(hours=1))
                assert await feed() == []
                assert await pool.fetchval("SELECT count(*) FROM crm_inbound_alert_outbox WHERE owner_id=$1", OWNER) == 0
                assert await asyncio.gather(capture(4), capture(5)) == [True, True]
                row, = await feed()
                assert row["title"] == TITLE and row["body"] == "" and row["unread"]
                assert "entirely private" not in repr(row) and row["live"] is False
                assert row["link"] == {"fn": "openInbox", "arg": "inbox"}
                assert (await feed(foreign)) == []
                assert not await capture(5)
                assert await sender.tick() == worker.TickResult.IDLE
                read = await client.post("/api/miniapp/notifications/read",
                                         headers=headers, json={"ids": [row["id_text"]]})
                assert read.status == 200 and (await read.json())["unread"] == 0
                clock[0] += outbox.BATCH_DELAY
                assert await sender.tick() == worker.TickResult.UNKNOWN
                bot.assert_awaited_once_with(OWNER, TITLE + ": 2", "#inbox")
                clock[0] += outbox.MIN_GAP
                assert await sender.tick() == worker.TickResult.IDLE
                bot.assert_awaited_once()
                assert (await feed())[0]["unread"] is False  # receipt can't revive it
                assert await capture(6)
                newest, = await feed()
                assert newest["id_text"] == row["id_text"] and newest["unread"]
                assert await outbox.set_enabled(pool, owner_id=OWNER, authenticated_actor_id=OWNER, enabled=False)
                read = await client.post("/api/miniapp/notifications/read",
                                         headers=headers, json={"ids": [row["id_text"]]})
                assert read.status == 200
                assert await capture(7)
                assert (await feed())[0]["unread"] is False
        finally:
            await pool.execute("DELETE FROM notification_feed WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM notification_settings WHERE user_id=$1", OWNER)
            await pool.execute("DELETE FROM inbox_messages WHERE account_id=$1", aid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)


def test_action_accepts_only_the_exact_inbox_and_opens_all():
    assert notifications.safe_link({"fn": "openInbox", "arg": "inbox"}) == {"fn": "openInbox", "arg": "inbox"}
    for other in (1, False, "https://bogus", "wait", "inbox:501"):
        assert notifications.safe_link({"fn": "openInbox", "arg": other}) is None
    node = shutil.which("node")
    if not node:
        pytest.skip("node for the frontend action contract")
    module = Path(__file__).resolve().parents[1] / "mini_app/queue_notifications_view.js"
    source = module.read_text().split("function compactQueueStyles", 1)[0]
    subprocess.run([node, "-e", source + """
      const assert = require('node:assert/strict');
      const args = [];
      global.window = {openInbox: value => args.push(value)};
      assert.equal(notificationDoor({fn:'openInbox', arg:'open elsewhere'}), null);
      notificationDoor({fn:'openInbox', arg:'inbox'})('inbox');
      assert.deepEqual(args,[false]);
    """], check=True, timeout=5)


async def test_feed_failure_cannot_discard_inbox_or_existing_bot_queue():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable full-schema PostgreSQL required")
    if urlsplit(dsn).hostname not in {"127.0.0.1", "::1", "localhost"}:
        pytest.fail("use local disposable PostgreSQL")
    async with asyncpg.create_pool(dsn, min_size=1) as pool:
        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,listener_enabled,acc_status)
            VALUES($1,'fixture-parity-fault','synthetic',true,true,'active') RETURNING id
        """, OWNER)
        try:
            await pool.execute("""
                CREATE FUNCTION synthetic_block_crm_feed() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                    IF NEW.owner_id = 953490883 AND NEW.live_key = 'crm_inbound' THEN
                        RAISE EXCEPTION 'synthetic unavailable notification feed';
                    END IF;
                    RETURN NEW;
                END $$;
                CREATE TRIGGER synthetic_crm_feed_trigger BEFORE INSERT ON notification_feed
                    FOR EACH ROW EXECUTE FUNCTION synthetic_block_crm_feed();
            """)
            assert await outbox.set_enabled(pool, owner_id=OWNER, authenticated_actor_id=OWNER, enabled=True)
            await pool.execute("UPDATE notification_settings SET leads=false WHERE user_id=$1", OWNER)
            assert await unified_inbox.record_incoming_with_alert(pool, OWNER, aid, {"peer_user_id": 19}, 1, "private")
            assert await pool.fetchval(
                "SELECT pending_count FROM crm_inbound_alert_outbox WHERE owner_id=$1", OWNER,
            ) is None
            await pool.execute("UPDATE notification_settings SET leads=true WHERE user_id=$1", OWNER)
            assert await unified_inbox.record_incoming_with_alert(pool, OWNER, aid, {"peer_user_id": 19}, 2, "private")
            assert await pool.fetchval("SELECT count(*) FROM inbox_messages WHERE account_id=$1", aid) == 2
            assert await pool.fetchval("SELECT count(*) FROM notification_feed WHERE owner_id=$1", OWNER) == 0
            assert await pool.fetchval(
                "SELECT pending_count FROM crm_inbound_alert_outbox WHERE owner_id=$1", OWNER,
            ) == 1
        finally:
            await pool.execute("DROP FUNCTION IF EXISTS synthetic_block_crm_feed() CASCADE")
            await pool.execute("DELETE FROM notification_settings WHERE user_id=$1", OWNER)
            await pool.execute("DELETE FROM inbox_messages WHERE account_id=$1", aid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
