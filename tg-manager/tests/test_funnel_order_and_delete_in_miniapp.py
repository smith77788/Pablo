"""Порядок шагов воронки и удаление воронки в мини-аппе (эпик S3).

В боте шаг двигается «⬆️/⬇️» (меняются местами текст и задержка соседних
шагов, номера остаются) и воронку можно удалить целиком; в мини-аппе не было
ни того, ни другого. Бот удаляет воронку по bot_id из кнопки без проверки
владельца, мини-апп — только свою.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990897, 990898
BOT, OTHER_BOT = 880991005, 880991006


def test_funnel_screen_offers_order_and_delete():
    ui = miniapp_source()
    assert "onclick=\"moveFunnelStep(${s.id},'up')\"" in ui
    assert "onclick=\"moveFunnelStep(${s.id},'down')\"" in ui
    assert 'onclick="deleteFunnel(this)"' in ui
    assert "'/api/miniapp/funnel/step/'+stepId+'/move'" in ui
    assert "_apiRaw('/api/miniapp/funnel/'+id,{method:'DELETE'" in ui


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_move_and_delete_are_owner_scoped():
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services import mini_app_funnels as F

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        bots = [BOT, OTHER_BOT]
        try:
            for bot, owner in ((BOT, OWNER), (OTHER_BOT, STRANGER)):
                await pool.execute(
                    "INSERT INTO managed_bots(token,bot_id,added_by,username) VALUES($1,$2,$3,'fixture')",
                    f"{bot}:synthetic-funnel", bot, owner)
            mine = await pool.fetchval(
                "INSERT INTO funnels(bot_id, name, trigger_type) VALUES($1,'моя','start') RETURNING id", BOT)
            theirs = await pool.fetchval(
                "INSERT INTO funnels(bot_id, name, trigger_type) VALUES($1,'чужая','start') RETURNING id", OTHER_BOT)
            steps = {}
            for n, (text, delay) in enumerate((("первый", 0), ("второй", 60), ("третий", 1440)), 1):
                steps[n] = await pool.fetchval(
                    "INSERT INTO funnel_steps(funnel_id, step_order, message_text, delay_minutes) "
                    "VALUES($1,$2,$3,$4) RETURNING id", mine, n, text, delay)
            foreign_step = await pool.fetchval(
                "INSERT INTO funnel_steps(funnel_id, step_order, message_text) VALUES($1,1,'чужой') RETURNING id",
                theirs)
            await pool.execute("INSERT INTO funnel_subscriptions(funnel_id, user_id) VALUES($1, 77)", mine)

            async def order():
                return [tuple(r) for r in await pool.fetch(
                    "SELECT step_order, message_text, delay_minutes FROM funnel_steps "
                    "WHERE funnel_id=$1 ORDER BY step_order", mine)]

            app = web.Application()
            F.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.post(f"/api/miniapp/funnel/step/{steps[3]}/move", json={"dir": "up"})
                assert r.status == 200
                assert await order() == [(1, "первый", 0), (2, "третий", 1440), (3, "второй", 60)]
                r = await client.post(f"/api/miniapp/funnel/step/{steps[1]}/move", json={"dir": "up"})
                assert r.status == 409
                r = await client.post(f"/api/miniapp/funnel/step/{steps[3]}/move", json={"dir": "down"})
                assert r.status == 409
                r = await client.post(f"/api/miniapp/funnel/step/{steps[1]}/move", json={"dir": "sideways"})
                assert r.status == 400
                r = await client.post(f"/api/miniapp/funnel/step/{foreign_step}/move", json={"dir": "down"})
                assert r.status == 404

                r = await client.delete(f"/api/miniapp/funnel/{theirs}")
                assert r.status == 404
                assert await pool.fetchval("SELECT count(*) FROM funnels WHERE id=$1", theirs) == 1
                r = await client.delete(f"/api/miniapp/funnel/{mine}")
                assert r.status == 200 and (await r.json())["ok"] is True
                assert await pool.fetchval("SELECT count(*) FROM funnel_steps WHERE funnel_id=$1", mine) == 0
                assert await pool.fetchval(
                    "SELECT count(*) FROM funnel_subscriptions WHERE funnel_id=$1", mine) == 0
                r = await client.delete(f"/api/miniapp/funnel/{mine}")
                assert r.status == 404
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM managed_bots WHERE bot_id = ANY($1::bigint[])", bots)
            await pool.close()

    asyncio.run(go())
