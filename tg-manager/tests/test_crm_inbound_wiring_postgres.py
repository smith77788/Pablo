"""The actual fleet ingress, database, worker and owner Telegram adapter."""
from datetime import UTC, datetime, timedelta
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from services import crm_inbound_outbox as outbox, crm_inbound_worker as worker, unified_inbox


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="requires disposable production-schema PostgreSQL")
async def test_fresh_fleet_message_reaches_only_opted_in_owner(monkeypatch):
    owner = 513490883
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,listener_enabled,acc_status) "
            "VALUES($1,'fixture-crm-wiring','no-session',true,true,'active') RETURNING id", owner)
        monkeypatch.setattr("config.MINI_APP_URL", "https://fixture.invalid/miniapp/")
        bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=6)))
        w = worker.CrmInboundWorker(pool=pool, transport=worker.owner_transport(bot), enabled=True)
        t = [datetime.now(UTC)]
        monkeypatch.setattr(outbox, "_now", lambda value: value or t[0])
        try:
            peer = {"peer_user_id": 81}
            text = "ENC: literal user content, not ciphertext"
            assert await unified_inbox.record_incoming_with_alert(pool, owner, aid, peer, 1, text)
            assert await w.tick() == worker.TickResult.IDLE
            assert not bot.send_message.await_count
            assert await outbox.set_enabled(pool, owner_id=owner, authenticated_actor_id=owner, enabled=True)
            assert not await unified_inbox.record_incoming_with_alert(pool, owner, aid, peer, 1, text)
            assert await unified_inbox.record_incoming_with_alert(pool, owner, aid, peer, 2, text)
            assert await w.tick() == worker.TickResult.IDLE
            t[0] += timedelta(seconds=61)
            assert await w.tick() == worker.TickResult.DELIVERED
            assert await w.tick() == worker.TickResult.IDLE
            args, kwargs = bot.send_message.await_args
            assert args == (owner, "Новые входящие в CRM: 1") and bot.send_message.await_count == 1
            assert kwargs["reply_markup"].inline_keyboard[0][0].web_app.url.endswith("#inbox")
            private_enc = await pool.fetchval("SELECT text_enc FROM inbox_messages WHERE account_id=$1 AND msg_id=2", aid)
            from services.token_vault import decrypt_token
            assert private_enc != text and decrypt_token(private_enc) == text
        finally:
            await pool.execute("DELETE FROM inbox_messages WHERE account_id=$1", aid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            await pool.execute("DELETE FROM notification_settings WHERE user_id=$1", owner)
