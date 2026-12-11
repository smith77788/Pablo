"""A dispatch crash may not turn an unavailable journal into a saved zero receipt."""
import json
from unittest.mock import AsyncMock

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["standalone", "child", "pruned", "existing", "late_receipt", "empty_after_error", "empty_known"])
async def test_dispatch_crash_preserves_confirmed_receipt_after_primary_reader_error(
    monkeypatch, migrated_local_dsn, shape,
):
    from services import op_worker

    announce, notify = AsyncMock(), AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(op_worker, "_notify_owner_about_op", notify)
    original = op_worker._retrying_fetchrow
    journal_reads = []

    async def fail_only_journal(pool, sql, *args, **kwargs):
        if shape != "empty_known" and kwargs.get("log_ctx", "").startswith("[journal_counters "):
            journal_reads.append(args)
            raise OSError("synthetic results reader temporarily unavailable")
        return await original(pool, sql, *args, **kwargs)

    monkeypatch.setattr(op_worker, "_retrying_fetchrow", fail_only_journal)
    monkeypatch.setattr(op_worker, "_classify_op_error", lambda exc: "fatal")
    monkeypatch.setattr(op_worker, "_run_op_task", AsyncMock(side_effect=RuntimeError("synthetic prologue")))
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        row = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,status,claimed_by,started_at,
                                          done_items,total_items,retry_count,max_retries,params)
               VALUES(9718490,'check_owned_restrictions','running',$1,clock_timestamp(),1,3,0,0,'{}')
               RETURNING id,owner_id,op_type,params,started_at AS dispatch_claimed_at""",
            op_worker._WORKER_ID,
        )
        oid = row["id"]
        if not shape.startswith("empty"):
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status) "
                "VALUES($1,1,'synthetic-target','ok'),($1,2,'synthetic-target','error')",
                oid,
            )
        if shape == "child":
            await pool.execute(
                """INSERT INTO operation_queue(owner_id,op_type,status,params)
                   VALUES(9718490,'check_owned_restrictions','done',
                          jsonb_build_object('retry_of_op',$1::int))""", oid,
            )
        if shape == "pruned":
            await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", oid)
        if shape == "existing":
            await pool.execute(
                """UPDATE operation_queue SET result='{"status":"partial","ok":3}' WHERE id=$1""", oid,
            )
        if shape == "late_receipt":
            recover = op_worker._recover_prologue_journal

            async def interleave(*args):
                counts = await recover(*args)
                assert counts == (1, 0)
                await pool.execute(
                    """UPDATE operation_queue SET result='{"status":"partial","ok":3}' WHERE id=$1""", oid,
                )
                return counts

            monkeypatch.setattr(op_worker, "_recover_prologue_journal", interleave)
        await op_worker._run_op_task_guarded(pool, None, dict(row))
        saved = await pool.fetchrow(
            "SELECT status,result,retry_count,done_items,dead_letter_receipt_due_at FROM operation_queue WHERE id=$1",
            oid,
        )
        still_there = await pool.fetchval(
            "SELECT count(*) FROM operation_log WHERE op_id=$1 AND status='ok'", oid,
        )
        assert bool(journal_reads) is (shape != "empty_known")
        assert still_there == (0 if shape.startswith("empty") else 1)
        assert saved["retry_count"] == 0 and saved["done_items"] == 1
        assert saved["dead_letter_receipt_due_at"] is None
        result = json.loads(saved["result"])
        if shape == "late_receipt":
            assert saved["status"] == "partial"
            assert result == {"status": "partial", "ok": 3}
            announce.assert_not_awaited()
            notify.assert_not_awaited()
            return
        if shape in {"standalone", "empty_known"}:
            known = shape == "standalone"
            assert saved["status"] == ("partial" if known else "failed"), saved
            assert (result["ok"], result["failed"]) == (int(known), 0)
            assert "journal_unavailable" not in result
            announce.assert_awaited_once()
        else:
            assert saved["status"] == "failed"
            if shape == "existing":
                assert result == {"status": "partial", "ok": 3}
            else:
                assert result["journal_unavailable"] is True
                assert "ok" not in result and "failed" not in result
            announce.assert_not_awaited()
            notice = notify.await_args.args[3]
            assert "Попробуйте запустить" not in notice
            assert "Сверьте фактический результат" in notice
        notify.assert_awaited_once()
