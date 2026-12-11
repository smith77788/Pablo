"""The Geo list and detail agree with the signed operation cancellation."""
import asyncio
from contextlib import AsyncExitStack
import json
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
def test_cancelled_creation_is_not_running_even_with_stale_plan(monkeypatch):
    from services import mini_app_api, mini_app_presence, operation_bus
    from services.mini_app_auth import make_token

    owner, other = 9123401, 9123402
    secret = "1:geo-cancel-fixture"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock(return_value=False))

    async def run():
        async with (
            asyncpg.create_pool(DSN, min_size=2, max_size=8) as pool,
            AsyncExitStack() as cleanup,
        ):
            async def submit(uid, kind, params, **kwargs):
                op_id = await operation_bus.submit(pool, uid, kind, params, **kwargs)
                # Register as soon as a synthetic row exists, even if a later
                # assertion fails. A different owner or ID remains untouched.
                cleanup.push_async_callback(
                    pool.execute, "DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2",
                    op_id, uid,
                )
                return op_id

            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1),($2)", owner, other)
            async def plan(name, settings=None):
                p = await pool.fetchval(
                    "INSERT INTO global_presence_plans(owner_id,asset_type,name_pattern,geo_selection,status) "
                    "VALUES($1,'channel',$2,$3::jsonb,'running') RETURNING id",
                    owner, name, json.dumps(settings or {}),
                )
                await pool.execute(
                    "INSERT INTO global_presence_targets(plan_id,asset_type,planned_name,status) "
                    "VALUES($1,'channel','North','done'),($1,'channel','West','pending')", p,
                )
                return p

            singles = await plan("Статус")
            wave = await plan("Серия", {"rollout_key":"fixture-cancelled","rollout_wave":1,"count":2})
            next_wave = await plan("Серия", {"rollout_key":"fixture-cancelled","rollout_wave":2,"count":2})
            await pool.execute("UPDATE global_presence_plans SET status='pending' WHERE id=$1", next_wave)
            pending_op = await submit(owner,"global_presence_channel",{"plan_id":wave},total_items=2)
            active_op = await submit(owner,"global_presence_channel",{"plan_id":singles},total_items=2)
            await pool.execute("UPDATE operation_queue SET status='running' WHERE id=$1",active_op)
            await submit(other,"global_presence_channel",{"plan_id":singles},total_items=9)
            # Related non-creation operations must not affect the plan.
            await submit(owner,"check_accounts_health",{"plan_id":singles},total_items=1)
            assert await operation_bus.cancel(pool,active_op,owner)
            assert await operation_bus.cancel(pool,pending_op,owner)
            assert await pool.fetchval(
                "SELECT status FROM global_presence_plans WHERE id=$1",singles) == "running"

            app=web.Application()
            mini_app_presence.setup_routes(app,pool)
            root="/api/miniapp/global_presence"
            async with TestClient(TestServer(app), headers={"Authorization":"Bearer "+make_token(owner,secret)}) as client:
                resp=await client.get(root)
                assert resp.status==200
                docs={p["id"]:p for p in (await resp.json())["plans"]}
                assert docs[singles]["status"]=="cancelled", docs[singles]
                assert docs[singles]["done_targets"]==1
                assert docs[wave]["status"]=="cancelled"
                assert docs[wave]["total_targets"]==4
                for p, op in ((singles,active_op), (wave,pending_op)):
                    response=await client.get(f"{root}/{p}")
                    result=await response.json()
                    assert response.status==200, result
                    assert result["plan"]["status"]=="cancelled"
                    assert result["creation_operation"]=={"id":str(op),"status":"cancelled"}
                    if p==wave:
                        assert result["rollout"][0]["status"]=="cancelled"
                # A newer accepted retry is real activity, not hidden by the old cancellation.
                retry=await submit(
                    owner,"global_presence_channel",{"plan_id":singles,"retry_of_op":active_op},
                    total_items=1,dedup_window_sec=0,
                )
                await pool.execute("UPDATE operation_queue SET status='running' WHERE id=$1",retry)
                resp=await client.get(root)
                docs={p["id"]:p for p in (await resp.json())["plans"]}
                assert docs[singles]["status"]=="running"
                await pool.execute("UPDATE operation_queue SET status='paused' WHERE id=$1",retry)
                resp=await client.get(root)
                docs={p["id"]:p for p in (await resp.json())["plans"]}
                assert docs[singles]["status"]=="paused"
    asyncio.run(run())
