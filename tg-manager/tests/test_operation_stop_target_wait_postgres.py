"""A stop request must not present unconfirmed target outcomes as settled."""
import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [False, True], ids=["detail", "live"])
@pytest.mark.parametrize("stored_null", [None, "null"], ids=["sql-null", "json-null"])
async def test_operation_targets_wait_for_the_persisted_stop_receipt(monkeypatch, live, stored_null):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    key, owner = "operation-stop-target-synthetic", 97112340
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    auth = {"Authorization": "Bearer " + make_token(owner, key)}
    foreign = {"Authorization": "Bearer " + make_token(owner + 1, key)}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        op = await pool.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items,params,result)
            VALUES($1,'check_accounts_health','cancelled',5,3,'{}',$2::jsonb) RETURNING id
        """, owner, stored_null)
        try:
            await pool.execute("""
                INSERT INTO operation_log(op_id,step_num,target,status,message)
                VALUES($1,1,'finished target','ok','synthetic proof'),
                      ($1,2,'in-flight target','started','synthetic started')
            """, op)
            app = web.Application()
            mini_app_operations.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                path = f"/api/miniapp/operation/{op}" + ("?view=live" if live else "")
                assert (await client.get(path, headers=foreign)).status == 404

                async def card():
                    r = await client.get(path, headers=auth)
                    assert r.status == 200
                    body = await r.json()
                    assert body["status"] == "cancelled"
                    assert body["targets"]["total"] == 5 and body["targets"]["seen"] == 2
                    assert sum(x["n"] for x in body["targets"]["states"]) == 5
                    return body["lifecycle"], {x["key"]: x for x in body["targets"]["states"]}

                phase, states = await card()
                assert phase == "stopping"
                assert "cancelled" not in states
                assert states["stop_pending"]["n"] == 2
                assert states["stop_pending"]["filter"] == ""
                assert states["done"]["n"] == 1
                assert states["needs_check"]["n"] == 1
                assert states["unlogged"]["n"] == 1

                await pool.execute("""
                    UPDATE operation_queue SET result='{"status":"cancelled"}'::jsonb
                    WHERE id=$1 AND owner_id=$2
                """, op, owner)
                phase, states = await card()
                assert phase == "stopped"
                assert "stop_pending" not in states
                assert states["cancelled"]["n"] == 2
                assert states["done"]["n"] == states["needs_check"]["n"] == states["unlogged"]["n"] == 1
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2", op, owner)
