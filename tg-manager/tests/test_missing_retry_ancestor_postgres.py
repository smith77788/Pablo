"""A deleted source row cannot read as a valid empty worker journal."""
import asyncpg
import pytest

from services import operation_bus, operation_retention, op_worker
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401
from tests.test_terminal_receipt_evidence_postgres import _operation, _receipt


@pytest.mark.asyncio
async def test_missing_grandparent_blocks_worker_and_admission(migrated_local_dsn, monkeypatch):
    monkeypatch.setattr(op_worker, "report_error", lambda *_a, **_kw: None)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        original = await _operation(pool)
        parent = await _operation(pool, parent=original)
        child = await _operation(pool, parent=parent, status="running")
        await pool.execute(
            "UPDATE operation_queue SET finished_at=now()-interval '8 days' WHERE id=$1", original,
        )
        await _receipt(pool, original, "fixture-done-before-retry")
        await _receipt(pool, parent, "fixture-done-in-previous-retry")

        assert await op_worker.completed_targets(pool, child) == {
            "fixture-done-before-retry", "fixture-done-in-previous-retry",
        }
        # B is recent, C is running, A is its old grandparent. Even the proposed
        # #768 direct-child retention guard does not protect A from this purge.
        assert await operation_retention.purge_week_old_operations(pool) == 1
        assert await pool.fetchval("SELECT 1 FROM operation_queue WHERE id=$1", original) is None
        assert await pool.fetchval("SELECT COUNT(*) FROM operation_log WHERE op_id=$1", original) == 0
        assert await operation_bus.retry_family_ids(pool, child) == [child, parent, original]

        with pytest.raises(op_worker.JournalUnreadable):
            await op_worker.completed_targets(pool, child)
        row = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", parent)
        assert (await operation_bus.retry_blocker(pool, parent, row))["reason"] == (
            "Часть истории повтора отсутствует. Новая операция не создана. Сверьте исходный результат."
        )


@pytest.mark.asyncio
async def test_original_without_parent_really_can_have_an_empty_journal(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        original = await _operation(pool, status="running")
        assert await op_worker.completed_targets(pool, original) == set()


@pytest.mark.asyncio
async def test_legacy_link_and_initial_missing_row_keep_existing_scope(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        missing = 2147483646
        assert await operation_bus.retry_family_ids(pool, missing, strict=True) == [missing]
        for marker in ("02147483646", "+2147483646", " 2147483646 "):
            op_id = await _operation(pool, parent=marker, status="running")
            assert await operation_bus.retry_family_ids(pool, op_id, strict=True) == [op_id, missing]
