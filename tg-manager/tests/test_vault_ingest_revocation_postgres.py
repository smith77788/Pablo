"""Delayed Business events are discarded under the exact local connection revocation."""
import asyncio
from datetime import datetime, timezone
import os
from types import SimpleNamespace as N
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest

from bot.handlers import business_vault as handler
from services import intent_sensor, vault_service as vault

OWNER, CHAT = 75753301, 75753302
REVOKED, OTHER = "fixture-vault-revoked", "fixture-vault-other-active"


def message(conn_id, msg_id, value):
    return N(
        business_connection_id=conn_id, chat=N(id=CHAT, full_name="Fixture"), message_id=msg_id,
        from_user=N(id=CHAT), date=datetime.now(timezone.utc), text=value,
    )


async def _real_pool():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("disposable loopback PostgreSQL required")
    return await asyncpg.create_pool(dsn, min_size=1, max_size=4)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["disabled", "disconnect_commits_first"])
async def test_disconnect_drops_delayed_new_edit_delete_and_side_effects(monkeypatch, mode):
    bot = N(send_message=AsyncMock())
    scan = AsyncMock()
    monkeypatch.setattr(intent_sensor, "scan_incoming", scan)
    async with await _real_pool() as pool:
        await vault.upsert_connection(pool, REVOKED, OWNER, OWNER, True, True, {})
        await vault.upsert_connection(pool, OTHER, OWNER, OWNER, True, True, {})
        await vault.set_notify_prefs(pool, OWNER, notify_deleted=True, notify_edited=True)
        try:
            await vault.archive_message(pool, message(REVOKED, 1, "fixture original"), OWNER, REVOKED)
            event = N(business_connection_id=REVOKED, chat=N(id=CHAT), message_ids=[1])
            if mode == "disconnect_commits_first":
                async with pool.acquire() as db:
                    async with db.transaction():
                        await vault.upsert_connection(db, REVOKED, OWNER, OWNER, False, False, {})
                        pending = asyncio.create_task(handler.on_business_message(
                            message(REVOKED, 2, "fixture delayed"), bot, pool,
                        ))
                        # Observe the actual row-lock wait in this synthetic DB.
                        for _ in range(100):
                            waiting = await pool.fetchval("""
                                SELECT EXISTS(
                                  SELECT 1 FROM pg_stat_activity
                                  WHERE pid<>pg_backend_pid() AND datname=current_database()
                                    AND wait_event_type='Lock'
                                    AND query LIKE '%WHERE connection_id=$1 AND is_enabled=TRUE FOR UPDATE%'
                                )
                            """)
                            if waiting:
                                break
                            await asyncio.sleep(.01)
                        assert waiting and not pending.done()
                    await asyncio.wait_for(pending, timeout=3)
            else:
                await vault.upsert_connection(pool, REVOKED, OWNER, OWNER, False, False, {})
                await handler.on_business_message(message(REVOKED, 2, "fixture delayed"), bot, pool)
            await handler.on_edited_business_message(
                message(REVOKED, 1, "fixture delayed edit"), bot, pool,
            )
            await handler.on_deleted_business_messages(event, bot, pool)

            archived = (await vault.list_messages(pool, OWNER, CHAT))["messages"]
            assert [(r["msg_id"], r["text"], r["edited"], r["deleted"]) for r in archived] == [
                (1, "fixture original", False, False),
            ]
            scan.assert_not_awaited()
            bot.send_message.assert_not_awaited()

            await handler.on_business_message(message(OTHER, 3, "fixture allowed"), bot, pool)
            assert [r["msg_id"] for r in (await vault.list_messages(pool, OWNER, CHAT))["messages"]] == [1, 3]
            scan.assert_awaited_once()
        finally:
            await pool.execute("DELETE FROM vault_messages WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM business_connections WHERE owner_id=$1", OWNER)


@pytest.mark.asyncio
async def test_active_event_never_borrows_another_connections_notification_preferences():
    bot = N(send_message=AsyncMock())
    async with await _real_pool() as pool:
        older = "fixture-vault-older-active"
        await vault.upsert_connection(pool, older, OWNER, OWNER, True, True, {})
        await vault.upsert_connection(pool, OTHER, OWNER, OWNER, True, True, {})
        await vault.set_notify_prefs(pool, OWNER, notify_deleted=False, notify_edited=False)
        await pool.execute(
            "UPDATE business_connections SET notify_deleted=TRUE, notify_edited=TRUE, updated_at=NOW()"
            " WHERE connection_id=$1", OTHER,
        )
        try:
            await vault.archive_message(pool, message(older, 1, "fixture original"), OWNER, older)
            await handler.on_edited_business_message(message(older, 1, "fixture recorded"), bot, pool)
            event = N(business_connection_id=older, chat=N(id=CHAT), message_ids=[1])
            await handler.on_deleted_business_messages(event, bot, pool)
            archived = (await vault.list_messages(pool, OWNER, CHAT))["messages"]
            assert [(r["text"], r["edited"], r["deleted"]) for r in archived] == [
                ("fixture recorded", True, True),
            ]
            bot.send_message.assert_not_awaited()
        finally:
            await pool.execute("DELETE FROM vault_messages WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM business_connections WHERE owner_id=$1", OWNER)
