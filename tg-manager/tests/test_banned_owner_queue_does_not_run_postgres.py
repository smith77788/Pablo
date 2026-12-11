"""A real queue selection holds a banned owner's operation until unbanned."""
from __future__ import annotations

import asyncio

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)

OWNER = 991884
OTHER_OWNER = 991885


@pytest.mark.asyncio
async def test_banned_owner_operation_waits_and_others_run(monkeypatch, migrated_local_dsn):
    from services import op_worker

    seen = []

    async def record_without_handler(_pool, _bot, row):
        seen.append(int(row["id"]))

    # The stand-in does not run the worker guard's finally block. Do not use
    # real process-wide active-state objects as its recording scratch space.
    monkeypatch.setattr(op_worker, "_active_op_ids", set())
    monkeypatch.setattr(op_worker, "_active_op_tasks", set())
    monkeypatch.setattr(op_worker, "_op_started_mono", {})
    monkeypatch.setattr(op_worker, "_active_lock", asyncio.Lock())
    monkeypatch.setattr(op_worker, "_shutting_down", False)
    monkeypatch.setattr(op_worker, "_run_op_task_guarded", record_without_handler)

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        assert await pool.fetchval("SELECT count(*) FROM operation_queue") == 0

        async def insert(owner):
            return await pool.fetchval(
                "INSERT INTO operation_queue(owner_id, op_type, params, status, total_items) "
                "VALUES($1,'check_accounts_health','{}','pending',10) RETURNING id",
                owner,
            )

        async def poll():
            await op_worker._process_pending(pool, None)
            await asyncio.gather(*tuple(op_worker._active_op_tasks))

        await pool.execute(
            "INSERT INTO platform_users(user_id,is_banned) VALUES($1,true),($2,false)", OWNER, OTHER_OWNER,
        )
        banned_op, ok_op = await insert(OWNER), await insert(OTHER_OWNER)
        await poll()
        assert seen == [ok_op], "операция забаненного владельца запустилась"
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", banned_op) == "pending"

        await pool.execute("UPDATE platform_users SET is_banned=false WHERE user_id=$1", OWNER)
        await poll()
        assert seen == [ok_op, banned_op], "после разбана операция не пошла"
