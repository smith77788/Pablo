"""Parking and wait-deadline closing must belong to the exact dispatch attempt."""
import datetime as dt
import json
import os
import uuid
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import op_owner_controls, op_worker as worker


@pytest.fixture
def local_dsn():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("needs disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    return dsn


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["park", "deadline"])
@pytest.mark.parametrize(
    "event", ["current", "new_epoch", "new_worker", "new_owner", "new_schedule", "cancelled", "wrong_context", "read_unavailable"],
)
async def test_wait_write_applies_only_to_current_dispatch(monkeypatch, local_dsn, phase, event):
    owner = 881000000000000 + uuid.uuid4().int % 10000000000000
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=worker._ACCT_WAIT_MAX_MIN + 5)
             if phase == "deadline" else None)
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=4) as pool:
        initial = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,done_items,total_items,
                                             result,acct_wait_since,claimed_by,started_at)
               VALUES($1,'check_accounts_health','running','{}',3,5,'{"prior":true}',
                      $2,$3,clock_timestamp()) RETURNING *""",
            owner, since, worker._WORKER_ID)
        op_id = initial["id"]
        await pool.execute("""INSERT INTO operation_log(op_id,step_num,target,status)
                              VALUES($1,1,'synthetic-1','ok')""", op_id)
        mutations = {
            "new_epoch": "started_at=started_at+interval '1 second',done_items=4",
            "new_worker": "claimed_by='successor-worker',done_items=4",
            "new_owner": "owner_id=owner_id+1,done_items=4",
            "new_schedule": "status='pending',scheduled_for=now()+interval '1 hour',"
                            "started_at=NULL,claimed_by=NULL,done_items=4",
            "cancelled": "status='cancelled',done_items=4",
        }
        updated = None
        real_read = worker._safe_fetchrow

        async def read_with_concurrency(_pool, sql, *args, **kwargs):
            nonlocal updated
            row = await real_read(_pool, sql, *args, **kwargs)
            observed = "[fleet_starved op=" if phase == "deadline" else "[requeue_no_acc op="
            if event == "read_unavailable" and observed in kwargs.get("log_ctx", ""):
                return None
            if event in mutations and updated is None and observed in kwargs.get("log_ctx", ""):
                assert row is not None
                async with pool.acquire() as other:
                    async with other.transaction():
                        await other.execute("UPDATE operation_queue SET " + mutations[event] + " WHERE id=$1", op_id)
                updated = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id)
            return row

        announced, notified = AsyncMock(), AsyncMock()
        monkeypatch.setattr(worker, "_safe_fetchrow", read_with_concurrency)
        monkeypatch.setattr(worker, "_announce_op_outcome", announced)
        monkeypatch.setattr(worker, "_notify_owner_about_op", notified)
        context_op = op_id + 1 if event == "wrong_context" else op_id
        token = worker._current_dispatch_attempt.set((context_op, owner, worker._WORKER_ID, initial["started_at"]))
        try:
            await worker._requeue_op_no_accounts(pool, op_id, owner_id=owner, reason="Synthetic wait")
            actual = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id)
            if event != "current":
                assert dict(actual) == dict(updated if updated is not None else initial)
                announced.assert_not_awaited()
                notified.assert_not_awaited()
            elif phase == "park":
                assert actual["status"] == "pending" and actual["scheduled_for"] is not None
                assert actual["acct_wait_since"] is not None
                assert actual["last_error"] == "Synthetic wait"
                assert json.loads(actual["result"]) == {"prior": True}
                announced.assert_not_awaited()
                notified.assert_not_awaited()
            else:
                assert actual["status"] == "partial"
                assert json.loads(actual["result"])["ok"] == 1
                announced.assert_awaited_once()
                notified.assert_awaited_once()
        finally:
            worker._current_dispatch_attempt.reset(token)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("elapsed", [False, True])
@pytest.mark.parametrize("event", ["paused_before_read", "late_pause", "changed_mind"])
async def test_same_attempt_applies_accepted_pause_without_losing_progress(
    monkeypatch, local_dsn, elapsed, event,
):
    owner = 882000000000000 + uuid.uuid4().int % 10000000000000
    age = worker._ACCT_WAIT_MAX_MIN + 10 if elapsed else 1
    async with asyncpg.create_pool(local_dsn, min_size=1, max_size=4) as pool:
        initial = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,done_items,total_items,
                                             result,acct_wait_since,claimed_by,started_at,
                                             error_msg,last_error,scheduled_for)
               VALUES($1,'check_accounts_health','running','{}',3,5,'{"prior":true}',
                      now()-make_interval(mins=>$2),$3,clock_timestamp(),
                      'previous error','previous wait',now()-interval '5 minutes')
               RETURNING *""", owner, age, worker._WORKER_ID)
        op_id = initial["id"]
        await pool.execute("""INSERT INTO operation_log(op_id,step_num,target,status)
                              VALUES($1,1,'synthetic-1','ok')""", op_id)
        real_read = worker._safe_fetchrow
        changed = False

        async def owner_pauses():
            async with pool.acquire() as other:
                ok, _ = await op_owner_controls.pause(other, op_id, owner)
                assert ok
                if event == "changed_mind":
                    ok, _ = await op_owner_controls.resume(other, op_id, owner)
                    assert ok

        async def read_with_pause(_pool, sql, *args, **kwargs):
            nonlocal changed
            row = await real_read(_pool, sql, *args, **kwargs)
            boundary = "[fleet_starved op=" if elapsed else "[requeue_no_acc op="
            if event != "paused_before_read" and not changed and boundary in kwargs.get("log_ctx", ""):
                changed = True
                await owner_pauses()
            return row

        if event == "paused_before_read":
            await owner_pauses()
        announced, notified = AsyncMock(), AsyncMock()
        monkeypatch.setattr(worker, "_safe_fetchrow", read_with_pause)
        monkeypatch.setattr(worker, "_announce_op_outcome", announced)
        monkeypatch.setattr(worker, "_notify_owner_about_op", notified)
        token = worker._current_dispatch_attempt.set((op_id, owner, worker._WORKER_ID, initial["started_at"]))
        try:
            await worker._requeue_op_no_accounts(pool, op_id, owner_id=owner, reason="Synthetic wait")
            actual = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id)
            if event != "paused_before_read":
                assert changed
            if event == "changed_mind":
                assert actual["status"] == ("partial" if elapsed else "pending")
                assert announced.await_count == int(elapsed)
                assert notified.await_count == int(elapsed)
            else:
                assert actual["status"] == "paused"
                assert actual["pause_requested"] is False
                assert actual["started_at"] is actual["claimed_by"] is actual["acct_wait_since"] is None
                for field in ("done_items", "total_items", "result", "scheduled_for",
                              "last_error", "error_msg", "finished_at"):
                    assert actual[field] == initial[field]
                assert await pool.fetchval("SELECT COUNT(*) FROM operation_log WHERE op_id=$1", op_id) == 1
                announced.assert_not_awaited()
                notified.assert_not_awaited()
        finally:
            worker._current_dispatch_attempt.reset(token)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
