"""Only current enabled Business connections can hand off private alerts."""
import os
from types import SimpleNamespace as N
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest

from bot.handlers import business_vault as h
from services import intent_sensor, vault_service as vault


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["new", "edit", "delete"])
@pytest.mark.parametrize("state", ["enabled", "disabled", "group", "revoked_while_preparing"])
async def test_event_side_effects_require_current_enabled_owner(monkeypatch, event, state):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("isolated PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    owner, connection = 71983001, f"scope-fixture-{event}-{state}"
    body = "fixture incoming text"
    chat = N(id=71983002, type="group" if state == "group" else "private")
    msg = N(chat=chat, text=body, business_connection_id=connection, message_ids=[1])
    bot = N(send_message=AsyncMock())
    intents = AsyncMock()
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        async def put(enabled):
            await vault.upsert_connection(pool, connection, owner, owner, True, enabled, {})

        async def archive(*_a, **_kw):
            if state == "revoked_while_preparing":
                await put(False)

        async def prefs(*_a, **_kw):
            if state == "revoked_while_preparing":
                await put(False)
            return {"notify_deleted": True, "notify_edited": True, "user_chat_id": owner}

        await put(state != "disabled")
        stored = AsyncMock(side_effect=archive)
        edit = AsyncMock(return_value={"changed": True, "direction": "in", "old": "before", "new": body})
        incoming = AsyncMock(return_value=[{"text": body}])
        deleted = AsyncMock(return_value=1)
        monkeypatch.setattr(vault, "archive_message", stored)
        monkeypatch.setattr(vault, "record_edit", edit)
        monkeypatch.setattr(vault, "deleted_incoming_rows", incoming)
        monkeypatch.setattr(vault, "mark_deleted", deleted)
        monkeypatch.setattr(vault, "get_notify_prefs", prefs)
        monkeypatch.setattr(vault, "direction_of", lambda *_: "in")
        monkeypatch.setattr(vault, "peer_of", lambda _: {"peer_user_id": chat.id})
        monkeypatch.setattr(vault, "text_of", lambda _: body)
        monkeypatch.setattr(intent_sensor, "scan_incoming", intents)
        target = {"new": h.on_business_message, "edit": h.on_edited_business_message,
                  "delete": h.on_deleted_business_messages}[event]
        try:
            await target(msg, bot, pool)
            if state in {"disabled", "group"}:
                for effect in (stored, edit, incoming, deleted):
                    effect.assert_not_awaited()
            else:
                {"new": stored, "edit": edit, "delete": deleted}[event].assert_awaited_once()
            effect, unrelated = (intents, bot.send_message) if event == "new" else (bot.send_message, intents)
            unrelated.assert_not_awaited()
            if state == "enabled":
                effect.assert_awaited_once()
                assert effect.await_args.args[2 if event == "new" else 0] == owner
            else:
                effect.assert_not_awaited()
        finally:
            await pool.execute("DELETE FROM business_connections WHERE connection_id=$1", connection)
