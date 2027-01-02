"""«Закрыть диалог» во «Входящих» мини-аппа (эпик S3, как в боте).

Бот удаляет диалог вместе с перепиской; мини-апп показывал «Входящие»
только для чтения. Закрыть можно только диалог своего бота.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990899, 990900
BOT, OTHER_BOT = 880991007, 880991008


def test_dialog_screen_offers_close():
    ui = miniapp_source()
    assert 'onclick="closeRelaySession(${Number(sessionId)})"' in ui
    assert "api('/api/miniapp/relay/session/'+sessionId, {method:'DELETE'})" in ui


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_close_is_owner_scoped_and_drops_messages():
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services import mini_app_bots as B

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        bots = [BOT, OTHER_BOT]
        try:
            for bot, owner in ((BOT, OWNER), (OTHER_BOT, STRANGER)):
                await pool.execute(
                    "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
                    f"{bot}:synthetic-relay", bot, owner)
            mine = await pool.fetchval(
                "INSERT INTO relay_sessions(bot_id, user_id) VALUES($1, 501) RETURNING id", BOT)
            theirs = await pool.fetchval(
                "INSERT INTO relay_sessions(bot_id, user_id) VALUES($1, 502) RETURNING id", OTHER_BOT)
            for sid in (mine, theirs):
                await pool.execute(
                    "INSERT INTO relay_messages(session_id, direction, text) VALUES($1,'in','привет')", sid)
            app = web.Application()
            B.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.delete(f"/api/miniapp/relay/session/{theirs}")
                assert r.status == 404
                assert await pool.fetchval("SELECT count(*) FROM relay_messages WHERE session_id=$1", theirs) == 1
                r = await client.delete(f"/api/miniapp/relay/session/{mine}")
                assert r.status == 200 and (await r.json())["ok"] is True
                assert await pool.fetchval("SELECT count(*) FROM relay_sessions WHERE id=$1", mine) == 0
                assert await pool.fetchval("SELECT count(*) FROM relay_messages WHERE session_id=$1", mine) == 0
                r = await client.delete(f"/api/miniapp/relay/session/{mine}")
                assert r.status == 404
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM relay_sessions WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.close()

    asyncio.run(go())
