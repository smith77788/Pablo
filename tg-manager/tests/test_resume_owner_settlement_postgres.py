"""Synthetic PostgreSQL controls: accept resume on either side of pause settlement."""
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations, op_owner_controls, op_worker
from services.mini_app_auth import make_token


class SettleAfterFirstUpdate:
    """Interleave the real settlement following the first control write."""
    def __init__(self, pool, op_id, owner):
        self.pool, self.op_id, self.owner = pool, op_id, owner
        self.settled = False

    def __getattr__(self, name):
        return getattr(self.pool, name)

    async def fetchrow(self, sql, *args):
        result = await self.pool.fetchrow(sql, *args)
        if not self.settled and "UPDATE operation_queue" in sql:
            self.settled = True
            await op_worker._settle_owner_interrupt(
                self.pool, self.op_id, None, "pause", owner_id=self.owner)
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["bot", "miniapp"])
@pytest.mark.parametrize("order", ["between", "after", "running", "terminal"])
async def test_resume_owner_operation_once_across_pause_settlement(monkeypatch, surface, order):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    key, owner = "synthetic-resume-settlement", 97112357
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    schedule = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0)

    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        operation = await pool.fetchval("""
            INSERT INTO operation_queue(
                owner_id, op_type, status, total_items, done_items, params,
                result, pause_requested, scheduled_for, started_at
            ) VALUES($1,'check_accounts_health',$2,5,3,'{}','{"kept":3}',
                     TRUE,$3,now()) RETURNING id
        """, owner, "cancelled" if order == "terminal" else "running", schedule)
        proxy = SettleAfterFirstUpdate(pool, operation, owner) if order == "between" else pool
        app = web.Application()
        mini_app_operations.setup_routes(app, proxy)
        try:
            async with TestClient(TestServer(app)) as client:
                async def resume(actor):
                    if surface == "bot":
                        ok, msg = await op_owner_controls.resume(proxy, operation, actor)
                        return ok, msg
                    r = await client.post(f"/api/miniapp/operation/{operation}/resume",
                                          headers={"Authorization": "Bearer " + make_token(actor, key)})
                    return r.status == 200, (r.status, await r.json())

                # Try the foreign request before installing the deterministic
                # interleaving; it must not change the owner's flag.
                if surface == "bot":
                    assert not (await op_owner_controls.resume(pool, operation, owner + 1))[0]
                else:
                    foreign_app = web.Application()
                    mini_app_operations.setup_routes(foreign_app, pool)
                    async with TestClient(TestServer(foreign_app)) as other:
                        response = await other.post(f"/api/miniapp/operation/{operation}/resume",
                                    headers={"Authorization": "Bearer " + make_token(owner + 1, key)})
                        assert response.status == 404
                assert await pool.fetchval(
                    "SELECT pause_requested FROM operation_queue WHERE id=$1", operation)

                if order == "after":
                    await op_worker._settle_owner_interrupt(pool, operation, None, "pause", owner_id=owner)
                outcome = await resume(owner)
                row = await pool.fetchrow("""
                    SELECT status, done_items, pause_requested, scheduled_for, result
                    FROM operation_queue WHERE id=$1 AND owner_id=$2
                """, operation, owner)
                assert outcome[0] is (order != "terminal"), (outcome, dict(row))
                assert row["status"] == {"running": "running", "terminal": "cancelled"}.get(order, "pending")
                assert row["pause_requested"] is (order == "terminal")
                assert row["done_items"] == 3 and row["scheduled_for"] == schedule
                assert row["result"] == '{"kept": 3}'
                assert not (await resume(owner))[0]
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2", operation, owner)


@pytest.mark.asyncio
@pytest.mark.parametrize("settled", ["paused", "cancelled"])
async def test_resume_rechecks_real_locked_row(settled):
    import asyncio

    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    owner = 97112358
    async with asyncpg.create_pool(dsn, min_size=2, max_size=2) as pool:
        operation = await pool.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,pause_requested)
            VALUES($1,'check_accounts_health','running','{}',TRUE) RETURNING id
        """, owner)
        try:
            async with pool.acquire() as worker, pool.acquire() as control:
                task = None
                try:
                    async with worker.transaction():
                        if settled == "paused":
                            await op_worker._settle_owner_interrupt(
                                worker, operation, None, "pause", owner_id=owner)
                        else:
                            await worker.execute("""
                                UPDATE operation_queue SET status='cancelled'
                                WHERE id=$1 AND owner_id=$2
                            """, operation, owner)
                        task = asyncio.create_task(op_owner_controls.resume(control, operation, owner))
                        async with asyncio.timeout(5):
                            while worker.get_server_pid() not in await worker.fetchval(
                                "SELECT pg_blocking_pids($1)", control.get_server_pid()
                            ):
                                await asyncio.sleep(.01)
                    assert (await asyncio.wait_for(task, 5))[0] is (settled == "paused")
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            row = await pool.fetchrow(
                "SELECT status,pause_requested FROM operation_queue WHERE id=$1", operation)
            assert tuple(row) == (("pending", False) if settled == "paused" else ("cancelled", True))
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1 AND owner_id=$2", operation, owner)
