"""PostgreSQL-only planned handoff of a local health attempt, no transport."""
import asyncio
from unittest.mock import AsyncMock

import asyncpg
import pytest

from tests.test_health_wait_attempt_fence_postgres import _isolated_migrated


@pytest.mark.asyncio
@pytest.mark.parametrize("condition", [
    "safe", "json_null", "same_worker_successor", "other_worker", "other_owner",
    "type_changed", "pause", "approval", "future", "cancelled", "receipt",
    "empty_object", "started", "still_cleaning", "unregistered", "claim_returns_while_closing", "legacy",
])
async def test_shutdown_health_handoff_preserves_exact_attempt(monkeypatch, condition):
    from services import op_worker as worker, shared_sessions

    owner = 9740491
    entered = asyncio.Event()
    exit_cleanup = asyncio.Event()
    child_stopped = []

    async def local_only(*_args):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            if condition == "still_cleaning":
                await exit_cleanup.wait()
            child_stopped.append(True)

    real_wait = asyncio.wait

    async def shutdown_after_claim_without_first_step(pool):
        # No await between create_task registration and the shutdown snapshot.
        # A separate committed state change is injected in the first wait.
        async def first_wait(tasks, *, timeout=None):
            if timeout == 91:
                for task in tasks:
                    task.cancel()
                if condition in changes:
                    await conn.execute("UPDATE operation_queue SET " + changes[condition] + " WHERE id=$1", op)
                before.append(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op))
            return await real_wait(tasks, timeout=0 if timeout == 91 else timeout)
        monkeypatch.setattr(worker.asyncio, "wait", first_wait)
        return await worker.shutdown(pool, grace_s=91)

    for name, value in (
        ("_active_lock", asyncio.Lock()), ("_accounts_lock", asyncio.Lock()),
        ("_active_op_ids", set()), ("_active_op_tasks", set()), ("_accounts_in_use", set()),
        ("_operation_account_locks", {}), ("_op_shares", {}), ("_op_started_mono", {}),
        ("_shutting_down", False), ("_SHUTDOWN_CANCEL_GRACE_S", .02),
    ):
        monkeypatch.setattr(worker, name, value)
    monkeypatch.setattr(worker, "_run_op_task_guarded", local_only)
    monkeypatch.setattr(worker._rguard, "release_executor_lease", AsyncMock())
    monkeypatch.setattr(shared_sessions, "close_all", AsyncMock())
    monkeypatch.setattr(shared_sessions, "refresh_from_db", AsyncMock())

    changes = {
        "same_worker_successor": "started_at=started_at+interval '1 second', done_items=7",
        "other_worker": "claimed_by='another-worker', done_items=7",
        "other_owner": "owner_id=9740492, done_items=7",
        "type_changed": "op_type='synthetic_nonhealth', done_items=7",
        "pause": "pause_requested=TRUE, done_items=7",
        "approval": "requires_approval=TRUE, done_items=7",
        "future": "scheduled_for=now()+interval '1 hour', done_items=7",
        "cancelled": "status='cancelled', done_items=7",
        "receipt": """result='{"completed":1}'::jsonb, done_items=7""",
        "empty_object": "result='{}'::jsonb, done_items=7",
        "json_null": "result='null'::jsonb",
    }
    before = []
    async with _isolated_migrated(monkeypatch) as (dsn, pool):
        conn = await asyncpg.connect(dsn)
        try:
            op_type = "synthetic_nonhealth" if condition == "legacy" else "check_accounts_health"
            op = await conn.fetchval(
                """INSERT INTO operation_queue(owner_id, op_type, status, params, total_items)
                    VALUES ($1,$2,'pending','{}'::jsonb,2) RETURNING id""", owner, op_type,
            )
            if condition == "unregistered":
                await conn.execute("UPDATE operation_queue SET status='running', claimed_by=$2, started_at=now(), done_items=7 WHERE id=$1", op, worker._WORKER_ID)
                worker._active_op_ids.add(op)
                before.append(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op))
                result = await worker.shutdown(pool, grace_s=0)
            elif condition == "claim_returns_while_closing":
                claimed = asyncio.Event()
                resume = asyncio.Event()
                fetch = worker._safe_fetch

                async def wait_after_real_claim(*args, **kwargs):
                    rows = await fetch(*args, **kwargs)
                    claimed.set()
                    await resume.wait()
                    return rows

                monkeypatch.setattr(worker, "_safe_fetch", wait_after_real_claim)
                polling = asyncio.create_task(worker._process_pending(pool, object()))
                try:
                    await asyncio.wait_for(claimed.wait(), 1)
                    before.append(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op))
                    assert before[-1]["status"] == "running"
                    result = await worker.shutdown(pool, grace_s=0)
                finally:
                    resume.set()
                    await polling
                await asyncio.sleep(0)
                assert not entered.is_set()
                assert op not in worker._active_op_ids
            else:
                await worker._process_pending(pool, object())
                assert op in worker._active_op_ids
                if condition in {"started", "still_cleaning"}:
                    await asyncio.wait_for(entered.wait(), 1)
                    before.append(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op))
                    result = await worker.shutdown(pool, grace_s=0)
                    assert bool(child_stopped) == (condition == "started")
                else:
                    result = await shutdown_after_claim_without_first_step(pool)
                    assert not entered.is_set()
            current = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op)
            if condition in {"safe", "json_null", "legacy"}:
                assert result["requeued"] == 1
                assert current["status"] == "pending"
                if condition != "legacy":
                    assert current["claimed_by"] is None
                assert current["result"] == before[-1]["result"]
            else:
                assert result["requeued"] == 0
                assert current == before[-1]
        finally:
            exit_cleanup.set()
            tasks = tuple(worker._active_op_tasks)
            if condition == "claim_returns_while_closing":
                # The canonical failure starts this local task after shutdown's
                # only cancel pass, so the test itself must always stop it.
                for task in tasks:
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await conn.close()
