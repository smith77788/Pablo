"""An already migrated queue does not need exclusive DDL at worker start."""
from __future__ import annotations

import asyncio
import time

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_migrated_start_can_repair_unrelated_row_before_terminal_lock_is_released(
    migrated_local_dsn, monkeypatch,
):
    from services import op_worker as worker

    monkeypatch.setattr(worker, "sharded_mode", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        ids = await pool.fetch(
            """INSERT INTO operation_queue (owner_id,op_type,status,params,started_at)
               VALUES (601,'check_accounts_health','done','{}'::jsonb,NULL),
                      (602,'check_accounts_health','running','{}'::jsonb, now()-interval '2 hours')
               RETURNING id""",
        )
        terminal, stale = (row["id"] for row in ids)
        start = time.monotonic()
        async with pool.acquire() as locked, locked.transaction():
            await locked.fetchval("SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", terminal)
            async def prepare():
                await worker._ensure_claimed_by_column(pool)
                await worker._reset_stale_running(pool)

            task = asyncio.create_task(prepare())
            done, _ = await asyncio.wait({task}, timeout=0.75)
            was_ready = task in done
            elapsed = time.monotonic()-start
            if was_ready:
                assert await locked.fetchval("SELECT status FROM operation_queue WHERE id=$1", stale) == "pending"
        await asyncio.wait_for(task, timeout=4)
        assert was_ready, f"worker could not repair unrelated status before lock release ({elapsed:.3f}s)"
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", terminal) == "done"
        assert await pool.fetchval("SELECT revive_total FROM operation_queue WHERE id=$1", stale) == 1


@pytest.mark.asyncio
async def test_boot_compatibility_still_creates_absent_columns(migrated_local_dsn, monkeypatch):
    from services import op_worker as worker

    monkeypatch.setattr(worker, "sharded_mode", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        # Private schema, not destructive changes to the migrated queue. The
        # DDL must target the same relation found by the schema catalog probe.
        async with pool.acquire() as conn:
            await conn.execute("CREATE SCHEMA legacy_queue")
            await conn.execute(
                "CREATE TABLE legacy_queue.operation_queue (LIKE public.operation_queue INCLUDING DEFAULTS)"
            )
            await conn.execute(
                """ALTER TABLE legacy_queue.operation_queue DROP COLUMN revive_mark,
                   DROP COLUMN revive_total, DROP COLUMN acct_wait_since,
                   DROP COLUMN pause_requested, DROP COLUMN claimed_by"""
            )
            await conn.execute("SET search_path TO legacy_queue,public")
            assert not await worker._queue_has_columns(conn, "revive_count", "revive_mark")
            await worker._ensure_claimed_by_column(conn)
            await worker._reset_stale_running(conn)
            assert await conn.fetchval(
                """SELECT COUNT(*) FROM pg_catalog.pg_attribute
                   WHERE attrelid='legacy_queue.operation_queue'::regclass AND attnum>0 AND NOT attisdropped
                   AND attname IN ('revive_count','revive_mark','revive_total','claimed_by','acct_wait_since','pause_requested')"""
            ) == 6
            assert await worker._queue_has_columns(conn, "revive_count", "revive_mark", "revive_total",
                                                   "claimed_by", "acct_wait_since", "pause_requested")
            await conn.execute("SET search_path TO pg_catalog")
            assert not await worker._queue_has_columns(conn, "claimed_by")
