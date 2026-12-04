"""Mini App launch receipt remains recoverable after response loss and completion."""
import asyncio
import os
from unittest.mock import AsyncMock, patch

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from database import db
from services import mini_app_api, mini_app_presence, operation_bus

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")


def test_geo_launch_receipt_survives_a_missed_response(monkeypatch):
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=10) as pool:
            owner, outsider = 244151, 244152
            app = web.Application()
            with patch.object(mini_app_api, "_get_uid", lambda req: int(req.headers["X-Owner"])):
                mini_app_presence.setup_routes(app, pool)
            try:
                plan, _ = await db.find_or_create_global_presence_plan(
                    pool, owner_id=owner, asset_type="channel", name_pattern="News",
                    username_pattern=None, geo_selection={}, account_selection={},
                    targets=[{"asset_type": "channel", "planned_name": "News"}], status="pending",
                )
                route = f"/api/miniapp/global_presence/{plan}"
                async with TestClient(TestServer(app), headers={"X-Owner": str(owner)}) as client:
                    # The client receives no usable result from its original launch response.
                    first = await client.post(route + "/launch")
                    assert first.status == 200
                    first.release()
                    queued_row = await pool.fetchrow(
                        "SELECT id, total_items FROM operation_queue WHERE owner_id=$1", owner,
                    )
                    queued = queued_row["id"]
                    assert queued_row["total_items"] == 1
                    for state in ("pending", "paused", "scheduled", "waiting_approval", "running", "done"):
                        await pool.execute("UPDATE operation_queue SET status=$2, created_at=now()-interval '20 minutes' WHERE id=$1", queued, state)
                        await pool.execute("UPDATE global_presence_plans SET status=$2 WHERE id=$1", plan, state)
                        answer = await client.get(route)
                        details = await answer.json()
                        assert details.get("creation_operation") == {"id": str(queued), "status": state}, state
                        attempts = await asyncio.gather(*(client.post(route + "/launch") for _ in range(4)))
                        assert [r.status for r in attempts] == [200] * 4, state
                        assert [(await r.json())["operation_id"] for r in attempts] == [str(queued)] * 4
                    # Even if a stale request just missed the route-level receipt,
                    # the locked submit does not enqueue after terminal completion.
                    restarted = await operation_bus.submit(
                        pool, owner, "global_presence_channel", {"plan_id": plan},
                        replay_presence_creation=True,
                    )
                    assert restarted == queued
                    assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", owner) == 1
                    for method, suffix in (("GET", ""), ("POST", "/launch")):
                        forbidden = await client.request(method, route + suffix, headers={"X-Owner": str(outsider)})
                        assert forbidden.status == 404
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM global_presence_plans WHERE owner_id=$1", owner)
    asyncio.run(scenario())
