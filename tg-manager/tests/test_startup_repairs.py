from __future__ import annotations

import logging
import os
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncpg
import pytest

from database.startup_repairs import apply_startup_repairs

log = logging.getLogger(__name__)
DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.asyncio
async def test_one_catalog_read_skips_only_proven_single_repairs_and_keeps_order():
    pool = AsyncMock()
    pool.fetch.return_value = [{"rel": "a", "col": "existing"}]
    skipped = "ALTER TABLE a ADD COLUMN IF NOT EXISTS existing TEXT"
    changes = [
        "ALTER TABLE a ADD COLUMN IF NOT EXISTS fresh TEXT",
        "ALTER TABLE a ADD COLUMN IF NOT EXISTS existing TEXT, ADD COLUMN other TEXT",
        "ALTER TABLE a ADD COLUMN IF NOT EXISTS existing TEXT; SELECT 1",
        "CREATE INDEX IF NOT EXISTS ix ON a(fresh)",
    ]
    await apply_startup_repairs(pool, [skipped, *changes], log)
    pool.fetch.assert_awaited_once()
    sql, rels, cols = pool.fetch.await_args.args
    assert "pg_catalog.pg_attribute" in sql and "pg_catalog.to_regclass" in sql
    assert rels == ["a", "a"] and cols == ["existing", "fresh"]
    assert [arg.args[0] for arg in pool.execute.await_args_list] == changes


@pytest.mark.asyncio
async def test_metadata_failure_uses_legacy_path_and_repair_errors_do_not_stop_later_work():
    pool = AsyncMock()
    pool.fetch.side_effect = RuntimeError("catalog unavailable")
    pool.execute.side_effect = [RuntimeError("repair blocked"), None]
    statements = ["ALTER TABLE a ADD COLUMN IF NOT EXISTS missing TEXT", "SELECT 1"]
    await apply_startup_repairs(pool, statements, log)
    assert [arg.args[0] for arg in pool.execute.await_args_list] == statements


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
async def test_existing_column_does_not_wait_for_a_hot_table_but_missing_one_is_added():
    hot, cold = (f"fixture_{uuid4().hex[:12]}" for _ in range(2))
    async with asyncpg.create_pool(DSN, min_size=2, max_size=3) as pool:
        await pool.execute(f"CREATE TABLE {hot} (already_present INTEGER)")
        await pool.execute(f"CREATE TABLE {cold} (id INTEGER)")
        try:
            existing = f"ALTER TABLE {hot} ADD COLUMN IF NOT EXISTS already_present INTEGER"
            missing = f"ALTER TABLE {cold} ADD COLUMN IF NOT EXISTS newly_added TEXT"
            async with pool.acquire() as blocker, blocker.transaction():
                await blocker.execute(f"LOCK TABLE {hot} IN ACCESS SHARE MODE")
                async with pool.acquire() as baseline:
                    async with baseline.transaction():
                        await baseline.execute("SET LOCAL lock_timeout='125ms'")
                        start = time.perf_counter()
                        with pytest.raises(asyncpg.LockNotAvailableError):
                            await baseline.execute(existing)
                        baseline_ms = (time.perf_counter() - start) * 1000
                async with pool.acquire() as actual:
                    async with actual.transaction():
                        await actual.execute("SET LOCAL lock_timeout='125ms'")
                        start = time.perf_counter()
                        await apply_startup_repairs(actual, [existing, missing], log)
                        improved_ms = (time.perf_counter() - start) * 1000
                        # If an exclusive attempt was made on hot, PostgreSQL
                        # would have aborted the transaction before this query.
                        assert await actual.fetchval("SELECT 1") == 1
            assert await pool.fetchval(
                """SELECT attname FROM pg_catalog.pg_attribute
                   WHERE attrelid=to_regclass($1) AND attname='newly_added'""", cold
            ) == "newly_added"
            print(f"no-op exclusive ALTER {baseline_ms:.1f} ms and timeout; catalog check + actual missing column {improved_ms:.1f} ms")
        finally:
            await pool.execute(f"DROP TABLE IF EXISTS {hot}, {cold}")
