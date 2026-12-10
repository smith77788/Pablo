"""Recovery must never publish an outcome not stored on its own observed attempt."""
from __future__ import annotations

import json
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from services import op_worker, recovery_engine


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "committed", "write_error", "zero_rows", "unknown_commit", "successor",
    "new_owner", "existing_receipt", "journal_unavailable", "owner_scoped_journal",
    "empty_receipt", "null_receipt", "journal_advanced", "approval_added", "schedule_moved",
    "params_changed", "already_held",
])
async def test_terminal_receipt_is_atomic_and_attempt_scoped(monkeypatch, case):
    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    if urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires isolated loopback PostgreSQL")

    name = "test_migration_atomic_dead_letter_" + uuid4().hex
    admin = await asyncpg.connect(dsn)
    announced = []
    owner = 9718051

    async def no_external_outcome(_pool, op_id, owner_id, _type, _params, status, ok, failed, **_kw):
        row = await _pool.fetchrow("SELECT status,result FROM operation_queue WHERE id=$1", op_id)
        announced.append((owner_id, status, ok, failed, dict(row)))

    # Test the receipt and resulting announcement, never contact Telegram.
    monkeypatch.setattr(op_worker, "_announce_op_outcome", no_external_outcome)
    monkeypatch.setattr(op_worker, "_active_op_ids", set())
    try:
        await admin.execute(f"CREATE DATABASE {name}")
        async with asyncpg.create_pool(dsn, database=name, min_size=1, max_size=3) as pool:
            await pool.execute("""
                CREATE TABLE operation_queue (
                    id bigint PRIMARY KEY, owner_id bigint, op_type text, status text, params jsonb,
                    started_at timestamptz, finished_at timestamptz, claimed_by text, retry_count int,
                    max_retries int, done_items int, total_items int, pause_requested bool,
                    acct_wait_since timestamptz, error_msg text, last_error text, result jsonb,
                    requires_approval bool DEFAULT FALSE, scheduled_for timestamptz
                );
                CREATE TABLE operation_log (op_id bigint, target text, status text);
                CREATE TABLE recovery_events (
                    id bigserial PRIMARY KEY, owner_id bigint, recovery_type text, target_type text,
                    target_id bigint, trigger text, action text, status text, severity text,
                    details jsonb, outcome jsonb, started_at timestamptz, completed_at timestamptz
                );
                INSERT INTO operation_queue
                    (id, owner_id,op_type,status,params,started_at,claimed_by,retry_count,max_retries,
                     done_items,total_items,pause_requested,acct_wait_since)
                VALUES
                    (1,9718051,'check_accounts_health','running','{}',now()-interval '24 hours',
                     'synthetic-old',3,3,1,3,FALSE,now()-interval '2 hours'),
                    (2,9718052,'check_accounts_health','failed','{}',now()-interval '24 hours',
                     'synthetic-other',3,3,1,3,FALSE,NULL);
                INSERT INTO operation_log VALUES (1,'local-good','ok'),(1,'local-bad','error');
            """)
            if case in {"write_error", "zero_rows"}:
                fault = ("RAISE EXCEPTION 'synthetic receipt write failed';"
                         if case == "write_error" else "RETURN NULL;")
                await pool.execute(f"""
                    CREATE FUNCTION synthetic_receipt_fault() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        IF NEW.result IS DISTINCT FROM OLD.result THEN {fault} END IF;
                        RETURN NEW;
                    END $$;
                    CREATE TRIGGER no_receipt BEFORE UPDATE ON operation_queue
                    FOR EACH ROW EXECUTE FUNCTION synthetic_receipt_fault();
                """)
            if case == "unknown_commit":
                original = asyncpg.Pool.fetchrow

                async def lost_ack(self, sql, *args, **kwargs):
                    row = await original(self, sql, *args, **kwargs)
                    if sql.lstrip().startswith("UPDATE operation_queue") and "RETURNING" in sql:
                        raise OSError("synthetic missing commit acknowledgement")
                    return row

                monkeypatch.setattr(asyncpg.Pool, "fetchrow", lost_ack)
            if case == "journal_unavailable":
                original = asyncpg.Pool.fetchrow

                async def journal_unavailable(self, sql, *args, **kwargs):
                    if "FROM operation_log" in sql:
                        raise OSError("synthetic unavailable journal")
                    return await original(self, sql, *args, **kwargs)

                monkeypatch.setattr(asyncpg.Pool, "fetchrow", journal_unavailable)
            if case == "owner_scoped_journal":
                await pool.execute("""
                    UPDATE operation_queue SET params='{"retry_of_op":2}' WHERE id=1;
                    INSERT INTO operation_log VALUES (2,'unrelated fixture evidence','ok');
                """)
            if case in {"empty_receipt", "null_receipt"}:
                await pool.execute("UPDATE operation_queue SET result=$1::jsonb WHERE id=1",
                                   "{}" if case == "empty_receipt" else "null")
            if case == "already_held":
                await pool.execute("UPDATE operation_queue SET pause_requested=TRUE WHERE id=1")
            if case in {"successor", "new_owner", "existing_receipt", "journal_advanced",
                        "approval_added", "schedule_moved", "params_changed"}:
                original_count = op_worker._journal_counters

                async def replace_attempt(*args, **kwargs):
                    result = await original_count(*args, **kwargs)
                    if case == "successor":
                        await pool.execute(
                            "UPDATE operation_queue SET claimed_by='new-worker',started_at=now() WHERE id=1"
                        )
                    elif case == "new_owner":
                        await pool.execute("UPDATE operation_queue SET owner_id=9718053 WHERE id=1")
                    elif case == "existing_receipt":
                        await pool.execute(
                            """UPDATE operation_queue SET result='{"original_receipt": true}' WHERE id=1"""
                        )
                    elif case == "journal_advanced":
                        await pool.execute("INSERT INTO operation_log VALUES (1,'local-late','ok')")
                    elif case == "approval_added":
                        await pool.execute("UPDATE operation_queue SET requires_approval=TRUE WHERE id=1")
                    elif case == "schedule_moved":
                        await pool.execute(
                            "UPDATE operation_queue SET scheduled_for=now()+interval '1 hour' WHERE id=1"
                        )
                    elif case == "params_changed":
                        await pool.execute("""UPDATE operation_queue SET params='{"changed":true}' WHERE id=1""")
                    return result

                monkeypatch.setattr(op_worker, "_journal_counters", replace_attempt)

            actions = await recovery_engine._queue_recovery(pool, None, owner)
            row = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=1")
            other = await pool.fetchrow("SELECT status,result,claimed_by FROM operation_queue WHERE id=2")
            assert tuple(other) == ("failed", None, "synthetic-other")
            if case in {"committed", "owner_scoped_journal", "empty_receipt", "null_receipt"}:
                result = json.loads(row["result"])
                assert (result["status"], result["ok"], result["failed"]) == ("partial", 1, 1)
                assert row["status"] == "partial" and row["finished_at"] and row["acct_wait_since"] is None
                assert len(actions) == len(announced) == 1
                assert announced[0][:4] == (owner, "partial", 1, 1)
                assert json.loads(announced[0][4]["result"]) == result
                assert await recovery_engine._queue_recovery(pool, None, owner) == []
                assert await pool.fetchval("SELECT count(*) FROM recovery_events") == 1
            elif case == "unknown_commit":
                assert row["status"] == "partial" and json.loads(row["result"])["ok"] == 1
                assert not actions and not announced
                assert await recovery_engine._queue_recovery(pool, None, owner) == []
                assert await pool.fetchval("SELECT count(*) FROM recovery_events") == 0
            else:
                assert row["status"] == "running"
                if case == "existing_receipt":
                    assert json.loads(row["result"]) == {"original_receipt": True}
                else:
                    assert row["result"] is None
                assert row["finished_at"] is None and row["acct_wait_since"] is not None
                assert not actions and not announced
                assert await pool.fetchval("SELECT count(*) FROM recovery_events") == 0
                if case == "journal_advanced":
                    # Reobserving fresh durable evidence is not reexecuting work.
                    monkeypatch.setattr(op_worker, "_journal_counters", original_count)
                    assert len(await recovery_engine._queue_recovery(pool, None, owner)) == 1
                    current = await pool.fetchval("SELECT result FROM operation_queue WHERE id=1")
                    assert json.loads(current)["ok"] == 2
    finally:
        try:
            await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        finally:
            await admin.close()
