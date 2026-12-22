"""Удаление сохранённого получателя подарков в мини-аппе (эпик S3, как в боте)."""
from __future__ import annotations

import asyncio
import os

import pytest

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990903, 990904


def test_saved_recipient_row_offers_delete():
    ui = miniapp_source()
    assert 'onclick="event.stopPropagation();gtDelSaved(${n},this)"' in ui
    assert "api('/api/miniapp/gifts/recipients/' + Number(r.id), {method:'DELETE'})" in ui


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_delete_is_owner_scoped():
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services import mini_app_stars as S

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        try:
            for u in (OWNER, STRANGER):
                await pool.execute(
                    "INSERT INTO platform_users(user_id) VALUES($1) ON CONFLICT DO NOTHING", u)
            mine = await pool.fetchval(
                "INSERT INTO gift_recipients(owner_id, name, username) VALUES($1,'Аня','anya_fixture') RETURNING id",
                OWNER)
            theirs = await pool.fetchval(
                "INSERT INTO gift_recipients(owner_id, name, username) VALUES($1,'Боря','borya_fixture') RETURNING id",
                STRANGER)
            app = web.Application()
            S.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.delete(f"/api/miniapp/gifts/recipients/{theirs}")
                assert r.status == 404
                assert await pool.fetchval("SELECT count(*) FROM gift_recipients WHERE id=$1", theirs) == 1
                r = await client.delete(f"/api/miniapp/gifts/recipients/{mine}")
                assert r.status == 200
                assert await pool.fetchval("SELECT count(*) FROM gift_recipients WHERE id=$1", mine) == 0
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM gift_recipients WHERE owner_id = ANY($1::bigint[])", [OWNER, STRANGER])
            await pool.execute("DELETE FROM platform_users WHERE user_id = ANY($1::bigint[])", [OWNER, STRANGER])
            await pool.close()

    asyncio.run(go())
