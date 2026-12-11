"""Pause acknowledges the committed owner row after a concurrent worker transition."""
from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


OWNER = 9729671
SECRET = "local-atomic-pause"
APPNAME = "infragram-fixture-atomic-pause"


async def wait_for_row_lock(observer):
    for _ in range(200):
        if await observer.fetchval("""
            SELECT EXISTS (SELECT 1 FROM pg_stat_activity
              WHERE application_name=$1 AND wait_event_type='Lock'
                AND query ILIKE '%UPDATE operation_queue%')
        """, APPNAME):
            return
        await asyncio.sleep(.01)
    pytest.fail("pause did not reach the owner row lock")


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["miniapp", "bot"])
@pytest.mark.parametrize("after", ["pending", "waiting_approval", "done"])
async def test_single_pause_uses_actual_status_at_write(migrated_local_dsn, monkeypatch, surface, after):
    from services import mini_app_api, mini_app_operations, op_owner_controls
    from services.mini_app_auth import make_token

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    async with AsyncExitStack() as stack:
        pool = await stack.enter_async_context(asyncpg.create_pool(
            migrated_local_dsn, min_size=1, max_size=2, server_settings={"application_name": APPNAME}))
        writer = await asyncpg.connect(migrated_local_dsn)
        stack.push_async_callback(writer.close)
        observer = await asyncpg.connect(migrated_local_dsn)
        stack.push_async_callback(observer.close)
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        client = await stack.enter_async_context(TestClient(TestServer(app)))

        async def pause(oid, owner=OWNER):
            if surface == "bot":
                ok, msg = await op_owner_controls.pause(pool, oid, owner)
                return ok, msg
            headers = {"Authorization": "Bearer " + make_token(owner, SECRET)}
            response = await client.post(f"/api/miniapp/operation/{oid}/pause", headers=headers)
            return response.status, await response.json()

        oid = await writer.fetchval("""
            INSERT INTO operation_queue(
              owner_id,op_type,status,params,total_items,done_items,started_at,
              acct_wait_since,scheduled_for,claimed_by)
            VALUES($1,'check_accounts_health','running','{"before":true}',7,3,
                   now(),now(),now()+interval '45 minutes','fixture-older-worker') RETURNING id
        """, OWNER)
        expected_result = {"status": "done", "ok": 3, "failed": 0, "total": 7,
                           "summary": "Сохранённый тестовый итог"}
        async with writer.transaction():
            before = await writer.fetchrow("SELECT * FROM operation_queue WHERE id=$1 FOR UPDATE", oid)
            await writer.execute("""
                UPDATE operation_queue SET status=$2,
                  requires_approval=($2='waiting_approval'),
                  started_at=CASE WHEN $2='done' THEN started_at END,
                  claimed_by=NULL,
                  finished_at=CASE WHEN $2='done' THEN now() END,
                  result=$3::jsonb
                WHERE id=$1
            """, oid, after, json.dumps(expected_result) if after == "done" else None)
            task = asyncio.create_task(pause(oid))
            try:
                await wait_for_row_lock(observer)
            except BaseException:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise
        response = await asyncio.wait_for(task, 5)
        saved = await observer.fetchrow("SELECT * FROM operation_queue WHERE id=$1", oid)
        assert (saved["scheduled_for"], saved["done_items"], saved["total_items"], saved["params"]) == (
            before["scheduled_for"], 3, 7, before["params"],
        )
        assert saved["claimed_by"] is None
        assert not saved["pause_requested"]
        assert saved["requires_approval"] is (after == "waiting_approval")
        if after == "pending":
            assert saved["status"] == "paused" and saved["acct_wait_since"] is None
            assert response == (True, "Операция приостановлена.") if surface == "bot" else response == (200, {"ok": True, "status": "paused"})
        else:
            assert saved["status"] == after and saved["acct_wait_since"] == before["acct_wait_since"]
            assert response[0] is False if surface == "bot" else response[0] == 409
        if after == "done":
            assert saved["finished_at"] and json.loads(saved["result"]) == expected_result

        denied = await pause(oid, OWNER + 1)
        assert denied[0] is False if surface == "bot" else denied[0] == 404
        assert await observer.fetchrow("SELECT * FROM operation_queue WHERE id=$1", oid) == saved


@pytest.mark.asyncio
async def test_single_pause_refuses_a_rejected_write_without_acknowledging_it(migrated_local_dsn, monkeypatch):
    from services import mini_app_api, mini_app_operations, op_owner_controls
    from services.mini_app_auth import make_token

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        oid = await pool.fetchval("""
            INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items,acct_wait_since)
            VALUES($1,'check_accounts_health','pending',7,3,now()) RETURNING id
        """, OWNER)
        before = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", oid)
        await pool.execute("""
            CREATE FUNCTION fixture_refuse_pause() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF NEW.status = 'paused' OR NEW.pause_requested THEN
                RAISE EXCEPTION 'synthetic rejected write';
              END IF;
              RETURN NEW;
            END;
            $$;
            CREATE TRIGGER fixture_refuse_pause BEFORE UPDATE ON operation_queue
            FOR EACH ROW EXECUTE FUNCTION fixture_refuse_pause();
        """)
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            headers = {"Authorization": "Bearer " + make_token(OWNER, SECRET)}
            response = await client.post(f"/api/miniapp/operation/{oid}/pause", headers=headers)
            assert response.status == 500
            assert (await response.json())["error"] == "Не удалось приостановить операцию"
        with pytest.raises(asyncpg.PostgresError, match="synthetic rejected write"):
            await op_owner_controls.pause(pool, oid, OWNER)
        assert await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", oid) == before
