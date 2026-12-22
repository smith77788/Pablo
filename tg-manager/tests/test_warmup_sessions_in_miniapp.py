"""Сессии прогрева из бота — управление в мини-аппе.

Сессию прогрева (warmup_sessions) заводят в боте, и только там её можно
было увидеть, остановить и удалить. Мини-апп теперь показывает свои сессии
под планами прогрева, читает журнал, ставит на паузу, возвращает в работу и
удаляет. Чужая сессия — 404; завершённую паузой не воскресить.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990881, 990882


def test_warmup_screen_shows_and_manages_sessions():
    ui = miniapp_source()
    assert "wuSessions();" in ui
    assert "const base = '/api/miniapp/warmup/sessions';" in ui
    assert "'/status', {method:'POST'" in ui
    assert "{method:'DELETE'}" in ui


def test_no_run_now_from_the_mini_app():
    # «Запустить сейчас» в боте обходит очередь операций; в мини-апп не переносим.
    from services import mini_app_warmup_sessions as ws
    with open(ws.__file__, encoding="utf-8") as f:
        src = f.read()
    assert "run_warmup_session" not in src.split('"""', 2)[2]


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_sessions_are_owner_scoped_and_status_is_bounded():
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services import mini_app_warmup_sessions as W

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        who = {"uid": OWNER}
        M._get_uid = lambda r: who["uid"]
        ins = ("INSERT INTO warmup_sessions(owner_id, account_ids, target_refs, plan_type, status) "
               "VALUES($1,$2,$3,'gentle',$4) RETURNING id")
        try:
            await pool.execute("DELETE FROM warmup_sessions WHERE owner_id = ANY($1::bigint[])", [OWNER, STRANGER])
            mine = await pool.fetchval(ins, OWNER, [1, 2], ["@a", "@b", "@c"], "active")
            done = await pool.fetchval(ins, OWNER, [1], ["@a"], "completed")
            alien = await pool.fetchval(ins, STRANGER, [9], ["@z"], "active")
            await pool.execute(
                "INSERT INTO warmup_session_log(session_id, account_id, action_type, target, success) "
                "VALUES($1, 1, 'read_messages', '@a', TRUE)", mine)
            app = web.Application()
            W.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.get("/api/miniapp/warmup/sessions")
                rows = (await r.json())["sessions"]
                assert [s["id"] for s in rows] == [mine]  # завершённая и чужая не видны
                assert rows[0]["accounts"] == 2 and rows[0]["targets"] == 3 and rows[0]["plan_label"] == "Мягкий"
                r = await client.get(f"/api/miniapp/warmup/sessions/{mine}")
                assert r.status == 200 and len((await r.json())["log"]) == 1
                r = await client.post(f"/api/miniapp/warmup/sessions/{mine}/status", json={"status": "paused"})
                assert r.status == 200
                assert await pool.fetchval("SELECT status FROM warmup_sessions WHERE id=$1", mine) == "paused"
                r = await client.post(f"/api/miniapp/warmup/sessions/{done}/status", json={"status": "active"})
                assert r.status == 404
                assert await pool.fetchval("SELECT status FROM warmup_sessions WHERE id=$1", done) == "completed"
                r = await client.post(f"/api/miniapp/warmup/sessions/{mine}/status", json={"status": "cancelled"})
                assert r.status == 400
                for path in (f"/api/miniapp/warmup/sessions/{alien}",):
                    assert (await client.get(path)).status == 404
                    assert (await client.delete(path)).status == 404
                assert (await client.post(f"/api/miniapp/warmup/sessions/{alien}/status",
                                          json={"status": "paused"})).status == 404
                assert await pool.fetchval("SELECT status FROM warmup_sessions WHERE id=$1", alien) == "active"
                r = await client.delete(f"/api/miniapp/warmup/sessions/{mine}")
                assert r.status == 200
                assert await pool.fetchval("SELECT count(*) FROM warmup_sessions WHERE id=$1", mine) == 0
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM warmup_sessions WHERE owner_id = ANY($1::bigint[])", [OWNER, STRANGER])
            await pool.close()

    asyncio.run(go())
