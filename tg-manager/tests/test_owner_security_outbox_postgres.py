"""Durable owner-only security delivery, including old queued restriction alerts."""
from __future__ import annotations

import asyncpg
import pytest

from services import notify_outbox, notify_topics as T, owner_safeword as sw
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401
from tests.test_notify_topics import _Bot, OWNER, GROUP


@pytest.mark.asyncio
async def test_private_security_markers_survive_storage_and_group_change(migrated_local_dsn):
    T.invalidate()
    try:
        async with asyncpg.create_pool(migrated_local_dsn, min_size=1) as pool:
            await pool.execute(
                "INSERT INTO notification_topic_settings(owner_id,mode,group_chat_id) VALUES($1,'group',$2)",
                OWNER, GROUP)
            text = "fixture owner alert" + sw.alert_suffix("synthetic-only")
            legacy = "🔐 <b>Вход в Infragram с нового устройства</b>\nfixture-device"
            assert await notify_outbox.enqueue(pool, OWNER, "restriction", text,
                                               topic="owner_security_dm")
            assert await notify_outbox.enqueue(pool, OWNER, "restriction", legacy)
            rows = await pool.fetch("SELECT text,topic FROM notification_outbox WHERE user_id=$1 ORDER BY id", OWNER)
            assert [(r["text"], r["topic"]) for r in rows] == [(text, "owner_security_dm"), (legacy, None)]
            # New group routing after enqueue must not widen the recipient.
            await pool.execute("UPDATE notification_topic_settings SET group_chat_id=$2 WHERE owner_id=$1",
                               OWNER, GROUP - 1)
            T.invalidate(OWNER)
            await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", OWNER)
            bot = _Bot()
            assert await notify_outbox.deliver_once(pool, bot) == 2
            assert [message[0] for message in bot.sent] == [OWNER, OWNER]
            assert all("message_thread_id" not in item[2] for item in bot.sent)
            assert bot.created == [] and bot.intros == []
            assert await pool.fetchval("SELECT COUNT(*) FROM notification_outbox WHERE user_id=$1", OWNER) == 0
            # Ordinary restriction notifications continue to respect group settings.
            await T.send(pool, bot, OWNER, "restriction", "fixture ordinary restriction")
            assert bot.sent[-1][0] == GROUP - 1
    finally:
        T.invalidate()
