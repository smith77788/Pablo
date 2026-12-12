"""A repeated stop must not interrupt a new worker pass for an already removed account."""

import asyncio
import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer


@pytest.mark.asyncio
async def test_repeated_account_stop_does_not_write_or_interrupt_again(monkeypatch):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import mini_app_api, mini_app_operations, operation_bus
    from services.mini_app_auth import make_token

    owner, secret = 9724433, "synthetic-account-stop-idempotence"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)

    def headers(uid):
        return {"Authorization": "Bearer " + make_token(uid, secret)}

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        oid = await pool.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items)
            VALUES($1,'check_accounts_health','running',
                   '{"account_ids":[701,702,703]}',3,1) RETURNING id
        """, owner)
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        path = f"/api/miniapp/operation/{oid}/stop_accounts"

        async def snapshot():
            return await pool.fetchrow("""
                SELECT status, params, done_items, result, xmin::text
                FROM operation_queue WHERE id=$1 AND owner_id=$2
            """, oid, owner)

        try:
            async with TestClient(TestServer(app)) as client:
                async def stop(ids, uid=owner, status=200):
                    async with client.post(path, headers=headers(uid), json={"account_ids": ids}) as r:
                        assert r.status == status, await r.text()
                        return await r.json()

                first, concurrent = await asyncio.gather(stop([701]), stop([701]))
                assert sum(row["restarting"] for row in (first, concurrent)) == 1
                assert all(row["stopped"] == [701] for row in (first, concurrent))
                assert sum(bool(row.get("unchanged")) for row in (first, concurrent)) == 1
                marked = await snapshot()
                assert not (await stop([701], owner + 1, 409)).get("ok")
                assert await snapshot() == marked

                # Simulate the next active pass after the worker consumed its prior marker.
                # Do not launch a worker or Telegram call in this test.
                await pool.execute("""
                    UPDATE operation_queue SET params=params-'restart_pass'
                    WHERE id=$1 AND owner_id=$2
                """, oid, owner)
                new_pass = await snapshot()
                again = await stop([701, 701])
                assert again["ok"] and not again["restarting"], again
                assert again["unchanged"]
                assert "уже сняты" in again["message"]
                assert await snapshot() == new_pass  # no UPDATE, including tuple version

                # Mixing one old ID with a new one must still request a genuine stop.
                newer = await stop([701, 702])
                assert newer["restarting"] and newer["stopped"] == [701, 702]
                new_marked = await snapshot()
                assert new_marked["xmin"] != new_pass["xmin"]
                assert new_marked["done_items"] == new_pass["done_items"] == 1

                before_consumption = await stop([702])
                assert before_consumption["unchanged"] and not before_consumption["restarting"]
                assert await snapshot() == new_marked  # don't clear the original marker
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2", oid, owner)

        # A duplicate after the last removal was stored but before cancellation
        # did not originally finish must still reach the existing cancel door.
        pending = await pool.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,total_items)
            VALUES($1,'check_accounts_health','pending',
                   '{"account_ids":[801],"stopped_account_ids":[801]}',1) RETURNING id
        """, owner)
        try:
            result = await operation_bus.stop_accounts(pool, pending, owner, [801])
            assert result["ok"] and result["cancelled"]
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", pending) == "cancelled"
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2", pending, owner)
