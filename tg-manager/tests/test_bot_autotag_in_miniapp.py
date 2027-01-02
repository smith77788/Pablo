"""«Авто-теги по активности» в мини-аппе: теги activity:* для своего бота.

В боте (Активность → Авто-теги) это тариф Enterprise, а номер бота берётся
из кнопки без проверки владельца. Мини-апп расставляет теги только своему
боту, с тем же тарифом.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990893, 990894
BOT, OTHER_BOT = 880991003, 880991004


def test_engagement_screen_offers_autotag():
    ui = miniapp_source()
    assert 'onclick="engAutotag(this)"' in ui
    assert "'/api/miniapp/bot/'+bot+'/engagement/autotag'" in ui


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_autotag_is_owner_scoped_and_plan_gated(monkeypatch):
    plan = {"ok": True}

    async def fake_plan(_pool, _uid, _min):
        return plan["ok"]

    from bot.utils import subscription
    monkeypatch.setattr(subscription, "require_plan", fake_plan)

    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services import mini_app_bot_words as W

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        bots = [BOT, OTHER_BOT]
        try:
            for bot, owner in ((BOT, OWNER), (OTHER_BOT, STRANGER)):
                await pool.execute(
                    "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
                    f"{bot}:synthetic-autotag", bot, owner)
            await pool.execute(
                "INSERT INTO user_activity(bot_id, user_id, last_seen) VALUES "
                "($1, 1, now()), ($1, 2, now() - interval '3 days'), ($1, 3, now() - interval '60 days'), "
                "($2, 4, now())", BOT, OTHER_BOT)
            app = web.Application()
            W.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.post(f"/api/miniapp/bot/{BOT}/engagement/autotag", json={})
                d = await r.json()
                assert r.status == 200 and d["ok"] is True
                assert (d["hot"], d["warm"], d["cold"], d["lost"]) == (1, 1, 0, 1)
                tags = dict(await pool.fetch(
                    "SELECT user_id, tag FROM user_tags WHERE bot_id=$1 AND tag LIKE 'activity:%'", BOT))
                assert tags == {1: "activity:hot", 2: "activity:warm", 3: "activity:lost"}
                r = await client.post(f"/api/miniapp/bot/{OTHER_BOT}/engagement/autotag", json={})
                assert r.status == 404
                assert not await pool.fetchval("SELECT count(*) FROM user_tags WHERE bot_id=$1", OTHER_BOT)
                plan["ok"] = False
                r = await client.post(f"/api/miniapp/bot/{BOT}/engagement/autotag", json={})
                d = await r.json()
                assert d["locked"] is True and d["ok"] is False
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM user_tags WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.execute("DELETE FROM user_activity WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.close()

    asyncio.run(go())
