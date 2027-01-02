"""Private promise extraction must never give a raw transcript to a remote model."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from services import ai_gateway, crm_promises as cp

SENTINEL = "SYNTHETIC_PRIVATE_FIELD_1500"
DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="isolated PostgreSQL required")
@pytest.mark.parametrize("external_allowed", [False, True])
def test_private_scan_rules_preserve_receipts_without_gateway_egress(monkeypatch, external_allowed):
    import asyncpg

    calls = []

    async def intercepted_chat(messages, **kwargs):
        calls.append(messages)
        return ai_gateway.AiReply()

    monkeypatch.setattr(ai_gateway, "DIALOG_AI_EXTERNAL", external_allowed)
    monkeypatch.setattr(ai_gateway, "chat", intercepted_chat)

    async def scenario():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        owner, peer, bot = 994_150, 7_700_994_150, 994_150_001
        now = datetime.now(timezone.utc)
        try:
            for table in ("bot_sales_dialogs", "unified_contacts"):
                await pool.execute(f"DELETE FROM {table} WHERE owner_id=$1", owner)
            cid = str(await pool.fetchval(
                "INSERT INTO unified_contacts(owner_id, telegram_user_id, first_name) "
                "VALUES($1,$2,'Fixture') RETURNING id", owner, peer))
            history = [
                {"role": "user", "content": "Оплачу завтра.", "at": (now - timedelta(minutes=3)).isoformat()},
                {"role": "user", "content": SENTINEL + " private.fixture@example.invalid",
                 "at": (now - timedelta(minutes=2)).isoformat()},
            ]
            await pool.execute(
                "INSERT INTO bot_sales_dialogs(owner_id, bot_id, customer_chat_id, history, last_at) "
                "VALUES($1,$2,$3,$4::jsonb,$5)", owner, bot, peer, json.dumps(history), now)
            assert await cp.scan_contact(pool, owner + 1, cid, now=now) is None
            first = await cp.scan_contact(pool, owner, cid, now=now)
            second = await cp.scan_contact(pool, owner, cid, now=now)
            third = await cp.scan_contact(pool, owner, cid, now=now, only_new=True)
            items = await cp.list_for_contact(pool, owner, cid)
            stamp = await pool.fetchval(
                "SELECT scanned_until FROM crm_promise_scans WHERE owner_id=$1 AND contact_id=$2::uuid",
                owner, cid)
            assert first["by"] == "rules" and first["added"] == 1
            assert second["added"] == 0 and third["by"] == "none"
            assert len(items) == 1 and items[0]["who"] == "client"
            assert "Оплачу завтра" in items[0]["text"] and stamp is not None
            assert not calls, "raw private transcript reached the remote-model dispatch path"
            assert "локальн" in first["note"].lower()
        finally:
            for table in ("bot_sales_dialogs", "unified_contacts"):
                await pool.execute(f"DELETE FROM {table} WHERE owner_id=$1", owner)
            await pool.close()

    asyncio.run(scenario())
