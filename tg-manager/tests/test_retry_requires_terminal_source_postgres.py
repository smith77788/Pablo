"""Retry surfaces require a recognized terminal source."""
import os
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize(("state", "expected"), [
    ("running", 409), ("paused", 409), ("unrecognized", 409),
    (" CANCELLED ", 409), ("FAILED", 409),
    ("failed", 200), ("partial", 200), ("cancelled", 200),
])
async def test_only_terminal_source_can_be_retried(monkeypatch, state, expected):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("full disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import mini_app_api, mini_app_operations, operation_bus
    from services.mini_app_auth import make_token

    owner, secret = 9724483, "synthetic-terminal-retry-fence"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    auth = {"Authorization": "Bearer " + make_token(owner, secret)}
    foreign = {"Authorization": "Bearer " + make_token(owner + 1, secret)}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        oid = await pool.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,finished_at,result)
            VALUES($1,'mass_publish',$2,'{"channel_ids":[11,12]}',2,1,now(),
                   CASE WHEN $2='cancelled' THEN '{"status":"cancelled"}'::jsonb ELSE NULL END)
            RETURNING id
        """, owner, state)
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status,message) "
            "VALUES ($1,1,'11','error','synthetic failure')", oid)
        calls = []

        async def record_only(_pool, supplied_owner, kind, params, **kwargs):
            calls.append((supplied_owner, kind, params, kwargs))
            return 12345

        monkeypatch.setattr(operation_bus, "submit", record_only)
        try:
            app = web.Application()
            mini_app_operations.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                for action in ("retry", "retry_targets"):
                    url = f"/api/miniapp/operation/{oid}/{action}"
                    async with client.post(url, headers=foreign) as response:
                        assert response.status == 404
                    async with client.post(url, headers=auth) as response:
                        assert response.status == expected, (action, await response.text())

            for action in (operation_bus.resubmit_one, operation_bus.submit_retry_failed):
                result = await action(pool, owner, oid)
                if expected == 200:
                    assert result["ok"] and result["op_id"] == 12345
                else:
                    assert not result["ok"] and result["code"] == 409

            if expected == 200:
                assert len(calls) == 4
                for supplied_owner, kind, params, kwargs in calls:
                    assert (supplied_owner, kind) == (owner, "mass_publish")
                    assert params["retry_of_op"] == oid
                    assert params["channel_ids"] == [11]
                    assert kwargs["total_items"] == 1
            else:
                assert not calls
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", oid) == state
            assert await pool.fetchval("SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1", owner) == 1
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2", oid, owner)
