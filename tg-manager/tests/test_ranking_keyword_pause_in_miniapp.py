"""Пауза автопроверки слова в «Рейтинге» мини-аппа (эпик S3, как в боте).

В боте у слова есть «⏸/▶»: на паузе фоновый обход его не проверяет. В
мини-аппе слово можно было только снять с отслеживания вместе с историей.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990901, 990902
BOT = 880991009


def test_history_modal_offers_pause():
    ui = miniapp_source()
    assert 'onclick="rkhPause()"' in ui
    assert "'/api/miniapp/ranking/keyword/' + id + '/active'" in ui


def test_background_check_skips_paused_words():
    with open("services/ranking_checker.py", encoding="utf-8") as f:
        src = f.read()
    assert "WHERE tk.is_active = true" in src


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_pause_is_owner_scoped():
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services import mini_app_ranking as R

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        try:
            await pool.execute(
                "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
                f"{BOT}:synthetic-rank", BOT, OWNER)
            mine = await pool.fetchval(
                "INSERT INTO tracked_keywords(bot_id, owner_id, keyword) VALUES($1,$2,'кофе') RETURNING id",
                BOT, OWNER)
            theirs = await pool.fetchval(
                "INSERT INTO tracked_keywords(bot_id, owner_id, keyword) VALUES($1,$2,'чай') RETURNING id",
                BOT, STRANGER)
            app = web.Application()
            R.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.post(f"/api/miniapp/ranking/keyword/{mine}/active", json={"active": False})
                assert r.status == 200 and (await r.json())["is_active"] is False
                assert await pool.fetchval("SELECT is_active FROM tracked_keywords WHERE id=$1", mine) is False
                r = await client.get(f"/api/miniapp/ranking/history/{mine}")
                assert (await r.json())["is_active"] is False
                r = await client.post(f"/api/miniapp/ranking/keyword/{mine}/active", json={"active": True})
                assert (await r.json())["is_active"] is True
                r = await client.post(f"/api/miniapp/ranking/keyword/{theirs}/active", json={"active": False})
                assert r.status == 404
                assert await pool.fetchval("SELECT is_active FROM tracked_keywords WHERE id=$1", theirs) is True
                r = await client.post(f"/api/miniapp/ranking/keyword/{mine}/active", json={"active": "no"})
                assert r.status == 400
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM tracked_keywords WHERE bot_id=$1", BOT)
            await pool.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT)
            await pool.close()

    asyncio.run(go())
