"""Fleet intent receives only committed same-owner private Inbox admissions."""
import os
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import asyncpg
import pytest

from database import db
from services import audience_listener, intent_sensor, lead_desk, unified_inbox


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="requires isolated PG")
@pytest.mark.parametrize("case", ["owned_replay", "foreign", "group", "unreadable", "transferred_after_commit", "transferred_during_manager"])
async def test_fleet_intent_follows_positive_current_owner_admission(monkeypatch, case):
    owner, other, peer = 513490401, 513490402, 513490403
    calls = []

    async def notify(_pool, _bot, recipient, pref, _text, **_kwargs):
        calls.append((recipient, pref))
        return True

    monkeypatch.setattr(db, "notify_if_enabled", notify)
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"]) as pool:
        acc = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,listener_enabled,acc_status)
               VALUES($1,'fixture-crm-intent','synthetic',TRUE,TRUE,'active') RETURNING id""",
            other if case == "foreign" else owner,
        )
        await intent_sensor.add_rule(pool, owner, "fixture", None, "fixture-intent", True)
        original_record = unified_inbox.record_incoming_with_alert

        async def simulate_record(*args, **kwargs):
            if case == "unreadable":
                raise RuntimeError("synthetic unreadable inbox")
            result = await original_record(*args, **kwargs)
            await pool.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", other, acc)
            return result

        if case in {"unreadable", "transferred_after_commit"}:
            monkeypatch.setattr(unified_inbox, "record_incoming_with_alert", simulate_record)

        if case == "transferred_during_manager":
            async def manager_scope_lost(*_args):
                await pool.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", other, acc)
                return False
            monkeypatch.setattr(lead_desk, "on_manager_inbound", manager_scope_lost)

        async def get_sender():
            return NS(id=peer, first_name="Fixture", last_name=None, username="fixture")

        event = NS(message=NS(message="fixture private preview", id=51, date=datetime.now(timezone.utc)),
                   is_private=case != "group", sender_id=peer, get_sender=get_sender)
        try:
            await audience_listener._on_incoming_message(pool, None, owner, event, acc)
            if case == "owned_replay":
                await audience_listener._on_incoming_message(pool, None, owner, event, acc)

            owned = case == "owned_replay"
            assert await pool.fetchval("SELECT count(*) FROM inbox_messages WHERE owner_id=$1 AND account_id=$2",
                                       owner, acc) == int(owned or case.startswith("transferred_"))
            assert await pool.fetchval(
                "SELECT count(*) FROM unified_contacts WHERE owner_id=$1 AND telegram_user_id=$2",
                owner, peer) == int(owned)
            assert await pool.fetchval("SELECT count(*) FROM vault_intent_hits WHERE owner_id=$1", owner) == int(owned)
            assert calls == ([(owner, "leads")] if owned else [])
        finally:
            await pool.execute("DELETE FROM vault_intent_hits WHERE owner_id=$1", owner)
            await pool.execute("DELETE FROM vault_intent_rules WHERE owner_id=$1", owner)
            await pool.execute("DELETE FROM unified_contacts WHERE owner_id=$1", owner)
            await pool.execute("DELETE FROM organism_events WHERE owner_id=$1", owner)
            await pool.execute("DELETE FROM inbox_messages WHERE account_id=$1", acc)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", acc)
