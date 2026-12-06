"""A stale dispatch error must not mutate a successor or undo owner controls."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import op_worker

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
OWNER = 7_025_912_654


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("interleave", ["successor", "same-worker-new-attempt", "cancel", "paused", "approval", "schedule", "current", "write-race"])
def test_dispatch_error_mutates_only_its_exact_current_attempt(monkeypatch, retry, interleave):
    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    effects = []

    async def quiet(*args, **kwargs):
        effects.append("published-outcome")

    async def counters(*args, **kwargs):
        return 4, 0

    monkeypatch.setattr(op_worker, "_announce_op_outcome", quiet)
    monkeypatch.setattr(op_worker, "_notify_owner_about_op", quiet)
    monkeypatch.setattr(op_worker, "_journal_counters", counters)
    monkeypatch.setattr(op_worker, "_classify_op_error", lambda _: "retry" if retry else "fatal")

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
            raw = await pool.fetchrow(
                """INSERT INTO operation_queue(owner_id,op_type,status,claimed_by,started_at,done_items,total_items,
                                                retry_count,max_retries,result,last_error)
                   VALUES($1,'check_owned_restrictions','running',$2,clock_timestamp(),4,25,0,3,
                          '{"existing":true}'::jsonb,'current diagnostic')
                   RETURNING id,owner_id,op_type,params,started_at AS dispatch_claimed_at""",
                OWNER, op_worker._WORKER_ID)
            op = raw["id"]
            async def fail_after_interleave(*_):
                change = {"successor": "claimed_by='another-worker',started_at=started_at+interval '1 second',done_items=9",
                          "same-worker-new-attempt": "started_at=started_at+interval '1 second',done_items=9",
                          "cancel": "status='cancelled'", "paused": "pause_requested=TRUE",
                          "approval": "requires_approval=TRUE",
                          "schedule": "scheduled_for=clock_timestamp()+interval '1 hour'"}.get(interleave)
                if change:
                    await pool.execute(f"UPDATE operation_queue SET {change} WHERE id=$1", op)
                raise RuntimeError("synthetic queue preparation failure")

            monkeypatch.setattr(op_worker, "_run_op_task", fail_after_interleave)
            if interleave == "write-race":
                execute = op_worker._retrying_execute
                tripped = False

                async def before_cas(_pool, sql, *args, **kwargs):
                    nonlocal tripped
                    if not tripped and kwargs.get("where") in {"maybe_requeue", "op_close"}:
                        tripped = True
                        await pool.execute(
                            "UPDATE operation_queue SET claimed_by='another-worker',"
                            "started_at=started_at+interval '1 second',done_items=9 WHERE id=$1", op)
                    return await execute(_pool, sql, *args, **kwargs)

                monkeypatch.setattr(op_worker, "_retrying_execute", before_cas)
            try:
                await op_worker._run_op_task_guarded(pool, None, dict(raw))
                row = await pool.fetchrow(
                    """SELECT status,claimed_by,started_at,done_items,retry_count,result,last_error,
                              scheduled_for>now()+interval '50 minutes' AS future
                         FROM operation_queue WHERE id=$1""", op)
                state = {"write-race": "running", "successor": "running", "same-worker-new-attempt": "running", "cancel": "cancelled",
                         "paused": "paused", "approval": "waiting_approval", "schedule": "pending",
                         "current": "pending" if retry else "partial"}[interleave]
                assert row["status"] == state
                assert row["retry_count"] == (1 if interleave == "current" and retry else 0)
                assert bool(effects) is (interleave == "current" and not retry)
                if interleave in {"successor", "same-worker-new-attempt", "write-race"}:
                    assert row["started_at"] > raw["dispatch_claimed_at"]
                    assert row["claimed_by"] == ("another-worker" if interleave != "same-worker-new-attempt" else op_worker._WORKER_ID)
                    assert row["done_items"] == 9
                if interleave in {"paused", "approval", "schedule"}:
                    assert row["claimed_by"] is None and row["started_at"] is None
                    assert row["done_items"] == 4
                if interleave != "current":
                    assert json.loads(row["result"]) == {"existing": True}
                    assert row["last_error"] == "current diagnostic"
                if interleave == "schedule":
                    assert row["future"]
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
    asyncio.run(scenario())
