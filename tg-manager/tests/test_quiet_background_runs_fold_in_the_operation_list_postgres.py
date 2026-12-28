"""Чистые плановые прогоны активности и сетки контента не засоряют список (S1).

День активности (resource_activity) и пачка доставок сетки (content_mesh) —
плановые операции фоновых движков. Прошедшие чисто (готово, в журнале только
«ok») список операций по умолчанию не отдаёт; прогон со сбоем, незаконченный
и поставленный вручную остаются в списке. По фильтру своего типа видны все.
"""
import json

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_clean_scheduled_background_runs_fold(migrated_local_dsn, monkeypatch):
    owner, token = 993417, "1:fixture-quiet-fold"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        async def add(op, params, state="done"):
            return await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,label)
                   VALUES($1,$2,$3,$4::jsonb,$5) RETURNING id""",
                owner, op, state, json.dumps(params), op)

        async def log(op_id, status):
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status,message,outcome) "
                "VALUES($1,1,'@c',$2,'x',$3)", op_id, status,
                {"ok": "ok", "skip": "deferred", "error": "flood_wait"}[status])

        clean_day = await add("resource_activity", {"session_id": 1, "scheduled": True})
        await log(clean_day, "ok")
        empty_day = await add("resource_activity", {"session_id": 2, "scheduled": True})
        bad_day = await add("resource_activity", {"session_id": 3, "scheduled": True})
        await log(bad_day, "ok")
        await log(bad_day, "error")
        live_day = await add("resource_activity", {"session_id": 4, "scheduled": True},
                             state="running")
        clean_mesh = await add("content_mesh", {"mesh_id": 1, "scheduled": True})
        await log(clean_mesh, "ok")
        deferred_mesh = await add("content_mesh", {"mesh_id": 2, "scheduled": True})
        await log(deferred_mesh, "skip")
        manual_mesh = await add("content_mesh", {"mesh_id": 3})
        await log(manual_mesh, "ok")
        invite = await add("mass_invite", {})

        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        hdr = {"Authorization": "Bearer " + make_token(owner, token)}
        async with TestClient(TestServer(app)) as client:
            data = await (await client.get("/api/miniapp/operations", headers=hdr)).json()
            assert {r["id"] for r in data["operations"]} == {
                bad_day, live_day, deferred_mesh, manual_mesh, invite}
            assert data["total"] == 5

            days = await (await client.get("/api/miniapp/operations?op_type=resource_activity",
                                           headers=hdr)).json()
            assert {r["id"] for r in days["operations"]} == {
                clean_day, empty_day, bad_day, live_day}

            mesh = await (await client.get("/api/miniapp/operations?op_type=content_mesh",
                                           headers=hdr)).json()
            assert {r["id"] for r in mesh["operations"]} == {
                clean_mesh, deferred_mesh, manual_mesh}
