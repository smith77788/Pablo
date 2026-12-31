"""Owned bot's actual aggregate and chart receipt on a disposable database."""
from __future__ import annotations

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_bots
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_owned_bot_statistics_nonempty_real_rows(monkeypatch, migrated_local_dsn):
    owner, foreign, bot, other = 810001, 810002, 810003, 810004
    key = "synthetic-bot-statistics-signing"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1) as pool:
        await pool.execute(
            "INSERT INTO platform_users(user_id) VALUES($1),($2)", owner, foreign)
        await pool.execute(
            "INSERT INTO managed_bots(bot_id,token,added_by) VALUES ($1,'fixture-only-a',$2),($3,'fixture-only-b',$4)",
            bot, owner, other, foreign)
        await pool.execute(
            """INSERT INTO bot_users(bot_id,user_id,is_active,first_seen) VALUES
               ($1,11,true,now()),($1,12,false,now()),($1,13,true,now()-interval '2 days'),
               ($2,11,true,now()),($2,14,true,now())""", bot, other)
        await pool.execute(
            """INSERT INTO broadcasts(bot_id,message_text,sent_count,created_by) VALUES
               ($1,'fixture',4,$2),($1,'fixture',7,$2),($3,'fixture',99,$4)""", bot, owner, other, foreign)
        funnel = await pool.fetchval(
            "INSERT INTO funnels(bot_id,name,trigger_type) VALUES($1,'fixture','start') RETURNING id", bot)
        other_funnel = await pool.fetchval(
            "INSERT INTO funnels(bot_id,name,trigger_type) VALUES($1,'fixture','start') RETURNING id", other)
        await pool.execute(
            """INSERT INTO funnel_subscriptions(funnel_id,user_id,completed,dropped) VALUES
               ($1,11,true,false),($1,12,false,true),($1,13,false,false),($2,14,true,false)""",
            funnel, other_funnel)
        app = web.Application()
        mini_app_bots.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            path = f"/api/miniapp/bot/{bot}/stats"
            async def get(actor):
                headers = {"Authorization": f"Bearer {make_token(actor, key)}"} if actor else {}
                async with client.get(path, headers=headers) as response:
                    return response.status, await response.json()
            assert (await get(None))[0] == 401
            status, denied = await get(foreign)
            assert status == 404 and "aud_total" not in denied
            status, data = await get(owner)
            assert status == 200, data
            assert data["aud_total"] == 2 and data["aud_today"] == 2 and data["aud_week"] == 3
            assert data["broadcasts_total"] == 2 and data["broadcasts_sent"] == 11
            assert data["funnel_users"] == data["funnel_total_subs"] == 3
            assert data["funnel_completed"] == data["funnel_dropped"] == 1
            assert data["relay_sessions"] == 0 and data["active_replies"] == 0
            assert sorted(item["count"] for item in data["daily_growth"]) == [1, 2]
            assert "fixture-only" not in str(data)
