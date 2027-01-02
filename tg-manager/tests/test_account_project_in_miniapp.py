"""Проект аккаунта в мини-аппе: та же подпись, что в боте (CRM → Проект)."""
from __future__ import annotations

import asyncio
import os

import pytest
from services.mini_app_account_project import MAX_LEN, clean_project

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990895, 990896


def test_clean_project_matches_bot_rules():
    assert clean_project("  Магазин   №2 ") == (True, "Магазин №2")
    for empty in ("", "нет", "No", "-", None):
        assert clean_project(empty) == (True, None)
    assert clean_project("x" * MAX_LEN) == (True, "x" * MAX_LEN)
    assert clean_project("x" * (MAX_LEN + 1))[0] is False
    assert clean_project(5)[0] is False


def test_account_card_shows_and_edits_project():
    ui = miniapp_source()
    assert 'onclick="setAccProject(${a.id})"' in ui
    assert "'/api/miniapp/account/'+id+'/project'" in ui
    assert "${a.project?" in ui


def test_account_detail_returns_project():
    with open("services/mini_app_accounts.py", encoding="utf-8") as f:
        src = f.read()
    assert src.count("AS foreign_sessions, project, pool") == 2


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_project_is_owner_scoped():
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_account_project as P
        from services import mini_app_api as M

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        ids = []
        try:
            for owner in (OWNER, STRANGER):
                ids.append(await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id, phone, session_str) VALUES($1, $2, 'synthetic') RETURNING id",
                    owner, f"+1555{owner}"))
            mine, theirs = ids
            app = web.Application()
            P.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.post(f"/api/miniapp/account/{mine}/project", json={"project": " Магазин "})
                assert r.status == 200 and (await r.json())["project"] == "Магазин"
                assert await pool.fetchval("SELECT project FROM tg_accounts WHERE id=$1", mine) == "Магазин"
                r = await client.post(f"/api/miniapp/account/{mine}/project", json={"project": ""})
                assert r.status == 200
                assert await pool.fetchval("SELECT project FROM tg_accounts WHERE id=$1", mine) is None
                r = await client.post(f"/api/miniapp/account/{theirs}/project", json={"project": "чужой"})
                assert r.status == 404
                assert await pool.fetchval("SELECT project FROM tg_accounts WHERE id=$1", theirs) is None
                r = await client.post(f"/api/miniapp/account/{mine}/project", json={"project": "x" * 101})
                assert r.status == 400
                r = await client.post(f"/api/miniapp/account/{mine}/project", json={})
                assert r.status == 400
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM tg_accounts WHERE id = ANY($1::int[])", ids)
            await pool.close()

    asyncio.run(go())
