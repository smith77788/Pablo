"""Operation receipts aren't independent evidence of a Telegram account failure."""
import json
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

COUNTER = "infragram_op_physics_samples_omitted_total"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,progress,failed,audit_status", [
    ("done", 2, 0, "success"), ("partial", 1, 1, "partial"), ("failed", 0, 2, "failed"),
])
async def test_closed_operation_keeps_audit_without_invalid_physics_writes(
    monkeypatch, status, progress, failed, audit_status,
):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}

    from database import db
    from services import account_manager, bg_tasks, compliance_engine, op_worker

    owner, accounts = 9762630, [9762631, 9762632]
    op_type = "check_accounts_health"
    attempts, metrics, compliance = [], [], []

    def forbidden(*a, **k):
        pytest.fail("synthetic fixture must not open a Telegram client")

    async def quiet(*args, **kw):
        return None

    async def outcome(pool, bot, op_id, owner_id, params):
        await pool.execute("UPDATE operation_queue SET done_items=$2 WHERE id=$1", op_id, progress)
        return {"status": status, "ok": progress, "failed": failed}

    async def record(_pool, uid, account_id, kind, result, oid):
        compliance.append((uid, account_id, kind, result, oid))

    def metric(name, count=1, **labels):
        if name == COUNTER:
            metrics.append((count, labels))

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(bg_tasks, "_bg_tasks", set())
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setattr(db, "notify_if_enabled", quiet)
    monkeypatch.setattr(op_worker, "_notify_operation_accepted", quiet)
    monkeypatch.setattr(op_worker, "handler_for", lambda kind: outcome)
    monkeypatch.setattr(op_worker, "_reliability_metric", metric)
    monkeypatch.setattr(compliance_engine, "record", record)

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        class Witness:
            def __getattr__(self, key):
                return getattr(pool, key)

            async def execute(self, sql, *args):
                if "INSERT INTO op_telemetry" in sql:
                    attempts.append((args[0], args[3]))
                return await pool.execute(sql, *args)

        # Call the actual terminal worker entry for one exact already-claimed fixture,
        # rather than letting a shared CI queue pick another test's job.
        row = dict(await pool.fetchrow("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,
                done_items,started_at,claimed_by)
            VALUES($1,$2,'running',$3::jsonb,2,0,clock_timestamp(),$4)
            RETURNING *
        """, owner, op_type, json.dumps({"account_ids": accounts}), op_worker._WORKER_ID))
        oid = row["id"]
        original_pool = op_worker._db_pool
        op_worker.init_op_worker_pool(pool)
        try:
            await op_worker._run_op_task(Witness(), None, row)
            await bg_tasks.drain()
            assert (await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", oid)) == status
            saved = await pool.fetch("""
                SELECT account_id,result FROM operation_audit
                WHERE owner_id=$1 AND operation_id=$2 AND account_id=ANY($3::bigint[])
                ORDER BY account_id
            """, owner, oid, accounts)
            assert [tuple(r) for r in saved] == [(a, audit_status) for a in accounts]
            assert compliance == [(owner, None, op_type, "success" if status == "done" else status, oid)]
            physics = await pool.fetch("""
                SELECT account_id,outcome FROM op_telemetry WHERE owner_id=$1 ORDER BY account_id
            """, owner)
            expected = [(a, "success") for a in accounts] if status == "done" else []
            assert [tuple(r) for r in physics] == expected
            assert sorted(attempts) == expected, "don't schedule DB writes the schema must reject"
            assert metrics == ([] if status == "done" else [(2, {"audit_outcome": audit_status})])
        finally:
            op_worker.init_op_worker_pool(original_pool)
            await pool.execute("DELETE FROM op_telemetry WHERE owner_id=$1", owner)
            await pool.execute("DELETE FROM operation_audit WHERE owner_id=$1 AND operation_id=$2", owner, oid)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", oid)
