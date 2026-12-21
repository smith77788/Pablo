"""Offline: retention of another attempt during cancelled receipt recovery."""
import asyncio
from unittest.mock import AsyncMock

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401
from tests.test_terminal_receipt_evidence_postgres import OWNER, _operation, _receipt


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["delete", "prune", "sibling_contention", "unchanged_precision"])
@pytest.mark.parametrize("root_is_recovered", [False, True])
@pytest.mark.parametrize("sharded", [False, True])
async def test_orphan_receipt_respects_contributing_attempt(
    monkeypatch, migrated_local_dsn, change, root_is_recovered, sharded,
):
    from services import op_worker, operation_retention

    announce = AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(op_worker, "sharded_mode", lambda: sharded)
    read_counters = op_worker._journal_counters
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        parent = await _operation(pool, status="cancelled" if root_is_recovered else "failed")
        child = parent if root_is_recovered else await _operation(pool, parent=parent, status="cancelled")
        sibling = await _operation(pool, parent=parent, status="done")
        await pool.execute("UPDATE operation_queue SET finished_at=now()-interval '25 hours' WHERE id=$1", sibling)
        if change == "unchanged_precision":
            await pool.execute("UPDATE operation_queue SET params=$2::jsonb WHERE id=$1",
                               parent, '{"precision":0.12345678901234567890123456789}')
        await _receipt(pool, parent, "synthetic-ancestor")
        if not root_is_recovered:
            await _receipt(pool, child, "synthetic-child")
        await _receipt(pool, sibling, "synthetic-sibling")
        saw_counts = []
        conn = await pool.acquire() if change.endswith("contention") else None
        tx = None

        async def count_then_clear(chosen_pool, chosen_id, **kwargs):
            nonlocal tx
            result = await read_counters(chosen_pool, chosen_id, **kwargs)
            if chosen_id == child and not saw_counts:
                saw_counts.append(result)
                if change == "delete":
                    assert await operation_retention.clear_owner_completed_operations(pool, OWNER) == 1
                    assert await pool.fetchval("SELECT id FROM operation_queue WHERE id=$1", sibling) is None
                    assert await pool.fetchval("SELECT id FROM operation_queue WHERE id=$1", parent) == parent
                    assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", sibling) == 0
                elif change == "prune":
                    await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", sibling)
                    await pool.execute("DELETE FROM operation_log WHERE op_id=$1", sibling)
                elif conn is not None:
                    tx = conn.transaction()
                    await tx.start()
                    await conn.fetchrow("SELECT id FROM operation_queue WHERE id=$1 FOR NO KEY UPDATE",
                                        sibling)
            return result

        monkeypatch.setattr(op_worker, "_journal_counters", count_then_clear)
        try:
            closed = await asyncio.wait_for(op_worker._watchdog_cancelled_orphans(pool), 2)
        finally:
            if tx:
                await tx.rollback()
            if conn:
                await pool.release(conn)
        row = await pool.fetchrow("SELECT status,result FROM operation_queue WHERE id=$1", child)
        assert saw_counts == [(2 if root_is_recovered else 3, 0)]
        if change == "unchanged_precision":
            assert closed == 1 and row["status"] == "cancelled" and row["result"] is not None
            announce.assert_awaited_once()
            return
        assert (closed, tuple(row), announce.await_count) == (0, ("cancelled", None), 0)
        if change.endswith("contention"):
            assert await op_worker._watchdog_cancelled_orphans(pool) == 1
            assert announce.await_count == 1
