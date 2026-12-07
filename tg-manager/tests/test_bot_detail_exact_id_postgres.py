"""Signed bot detail HTTP contract against a disposable, migrated PostgreSQL."""

import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_bots
from services.mini_app_auth import make_token


@pytest.mark.asyncio
async def test_bot_detail_preserves_exact_wide_id_without_changing_visibility(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    owner, viewer, foreign = 97117401, 97117402, 97117403
    wide_id = 9007199254741011
    key = "bot-detail-synthetic-signing-key"
    private_marker = "synthetic-bot-token-never-in-detail"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)

    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as db:
        await db.execute(
            "INSERT INTO platform_users(user_id) VALUES ($1),($2),($3)", owner, viewer, foreign,
        )
        try:
            await db.execute("""
                INSERT INTO managed_bots(bot_id,token,username,added_by,dead_notified_at)
                VALUES($1,$2,'exact_id_fixture_bot',$3,now())
            """, wide_id, private_marker, owner)
            workspace = await db.fetchval("""
                INSERT INTO workspaces(owner_id,name) VALUES($1,'Bot ID fixture') RETURNING id
            """, owner)
            await db.execute("""
                INSERT INTO workspace_members(workspace_id,user_id,role) VALUES($1,$2,'viewer')
            """, workspace, viewer)
            app = web.Application()
            mini_app_bots.setup_routes(app, db)
            async with TestClient(TestServer(app)) as client:
                path = f"/api/miniapp/bot/{wide_id}"

                async def get(actor):
                    headers = {"Authorization": f"Bearer {make_token(actor, key)}"} if actor else {}
                    async with client.get(path, headers=headers) as reply:
                        return reply.status, await reply.json()

                assert (await get(None))[0] == 401
                foreign_reply = await get(foreign)
                assert foreign_reply[0] == 404 and "bot" not in foreign_reply[1]
                replies = [await get(actor) for actor in (owner, viewer)]

                await db.execute(
                    "DELETE FROM workspace_members WHERE workspace_id=$1 AND user_id=$2",
                    workspace, viewer,
                )
                assert await get(viewer) == foreign_reply

                for (status, payload), is_owned in zip(replies, (True, False), strict=True):
                    assert status == 200
                    bot = payload["bot"]
                    assert bot["is_owned"] is is_owned
                    assert type(bot["bot_id"]) is int and bot["bot_id"] == wide_id
                    assert "token" not in bot and "dead_notified_at" not in bot
                    assert private_marker not in repr(payload)
                    assert bot["bot_id_text"] == str(wide_id)
        finally:
            await db.execute("DELETE FROM workspaces WHERE owner_id=$1", owner)
            await db.execute("DELETE FROM managed_bots WHERE bot_id=$1", wide_id)
            await db.execute(
                "DELETE FROM platform_users WHERE user_id=ANY($1::bigint[])", [owner, viewer, foreign],
            )
