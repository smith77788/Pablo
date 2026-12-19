"""Offline: owner clears a retired ancestor while an orphan receipt awaits CAS."""
import asyncio
from unittest.mock import AsyncMock

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401
from tests.test_terminal_receipt_evidence_postgres import _operation, _receipt, OWNER


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["delete", "prune", "contention", "leaf_contention", "unchanged_precision"])
async def test_orphan_result_is_not_announced_if_owner_clears_ancestor(monkeypatch, migrated_local_dsn, change):
    from services import op_worker, operation_retention

    announce = AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(op_worker, "sharded_mode", lambda: False)
    read_counters = op_worker._journal_counters
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        parent = await _operation(pool)
        child = await _operation(pool, parent=parent, status="cancelled")
        await pool.execute("UPDATE operation_queue SET finished_at=now()-interval '25 hours' WHERE id=$1", parent)
        if change == "unchanged_precision":
            await pool.execute("UPDATE operation_queue SET params=$2::jsonb WHERE id=$1",
                               parent, '{"precision":0.12345678901234567890123456789}')
        await _receipt(pool, parent, "synthetic-ancestor")
        await _receipt(pool, child, "synthetic-child")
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
                    assert await pool.fetchval("SELECT id FROM operation_queue WHERE id=$1", parent) is None
                    assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", parent) == 0
                elif change == "prune":
                    await pool.execute("UPDATE operation_queue SET journal_pruned=TRUE WHERE id=$1", parent)
                    await pool.execute("DELETE FROM operation_log WHERE op_id=$1", parent)
                elif conn is not None:
                    tx = conn.transaction()
                    await tx.start()
                    await conn.fetchrow("SELECT id FROM operation_queue WHERE id=$1 FOR NO KEY UPDATE",
                                        child if change == "leaf_contention" else parent)
            return result

        monkeypatch.setattr(op_worker, "_journal_counters", count_then_clear)
        try:
            closed = await asyncio.wait_for(op_worker._watchdog_cancelled_orphans(pool), 2)
            if change == "leaf_contention":
                # The unrelated writer can lock the ancestor even while the child holder is alive.
                assert await pool.fetchval(
                    "SELECT id FROM operation_queue WHERE id=$1 FOR NO KEY UPDATE NOWAIT", parent,
                ) == parent
        finally:
            if tx:
                await tx.rollback()
            if conn:
                await pool.release(conn)
        row = await pool.fetchrow("SELECT status,result FROM operation_queue WHERE id=$1", child)
        assert saw_counts == [(2, 0)]
        if change == "unchanged_precision":
            assert closed == 1 and row["status"] == "cancelled" and row["result"] is not None
            announce.assert_awaited_once()
            return
        assert (closed, tuple(row), announce.await_count) == (0, ("cancelled", None), 0)
        if change.endswith("contention"):
            assert await op_worker._watchdog_cancelled_orphans(pool) == 1
            assert announce.await_count == 1


@pytest.mark.asyncio
async def test_ancestor_receipt_unknown_write_is_not_retried_or_announced(monkeypatch, caplog):
    from datetime import datetime, timezone

    from services import op_worker

    class UnknownWritePool:
        calls = 0

        async def execute(self, query, *args):
            assert "locked_family AS MATERIALIZED" in query
            self.calls += 1
            raise OSError("synthetic-private-write-error")

    pool = UnknownWritePool()
    announce = AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(op_worker, "sharded_mode", lambda: False)
    timestamp = datetime(2026, 12, 19, tzinfo=timezone.utc)
    assert not await op_worker._finish_cancelled_op(
        pool, 102, OWNER, "check_owned_restrictions", {}, {"ok": 0, "failed": 0}, 0,
        orphan_snapshot=(timestamp, timestamp, None, '{"retry_of_op":101}'),
        family_evidence=[{"id": 101, "params_text": "{}"},
                         {"id": 102, "params_text": '{"retry_of_op":101}'}],
    )
    assert pool.calls == 1
    announce.assert_not_awaited()
    assert "synthetic-private-write-error" not in caplog.text


@pytest.mark.asyncio
async def test_same_owner_siblings_keep_real_zero_and_announce_once_each(monkeypatch, migrated_local_dsn):
    from services import op_worker

    announce = AsyncMock()
    monkeypatch.setattr(op_worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(op_worker, "sharded_mode", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=6) as pool:
        ancestor = await _operation(pool)
        left = await _operation(pool, parent=ancestor, status="cancelled")
        right = await _operation(pool, parent=ancestor, status="cancelled")
        # No target has a receipt: the complete family legitimately counts zero.
        closed = await asyncio.wait_for(asyncio.gather(
            op_worker._watchdog_cancelled_orphans(pool),
            op_worker._watchdog_cancelled_orphans(pool),
        ), timeout=8)
        # The row cut admits one family writer at a time. A temporarily
        # contended receipt may close on the next ordinary watchdog pass.
        assert sum(closed) + await op_worker._watchdog_cancelled_orphans(pool) == 2
        rows = await pool.fetch(
            "SELECT id,(result->>'ok')::int AS ok,(result->>'failed')::int AS failed "
            "FROM operation_queue WHERE id=ANY($1::bigint[]) ORDER BY id", [left, right],
        )
        assert [tuple(row) for row in rows] == [(left, 0, 0), (right, 0, 0)]
        assert sorted(call.args[1] for call in announce.await_args_list) == [left, right]
        assert await op_worker._watchdog_cancelled_orphans(pool) == 0
        assert announce.await_count == 2
