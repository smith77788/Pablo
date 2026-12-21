"""Run the actual admin cleanup against an isolated, migrated PostgreSQL."""
import json

import asyncpg
import pytest

from services import op_status
from services.operation_retention import purge_week_old_operations
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_admin_cleanup_keeps_live_retry_sources_and_their_logs(migrated_local_dsn):
    owner, other = 920001, 920002
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        async def add(status, *, uid=owner, params=None, age_days=None):
            return await pool.fetchval(
                "INSERT INTO operation_queue(owner_id,op_type,status,params,finished_at) "
                "VALUES($1,'check_accounts_health',$2,$3::jsonb,"
                "now()-make_interval(days => $4)) RETURNING id",
                uid, status, json.dumps(params or {}), age_days,
            )

        async def log(op_id):
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'fixture','ok')",
                op_id,
            )

        sources, retries = [], []
        for i, status in enumerate(sorted(op_status.IN_FLIGHT)):
            source = await add("partial", age_days=8)
            sources.append(source)
            retries.append(await add(status, params={"retry_of_op": source if i % 2 else str(source)}))

        foreign_only = await add("failed", age_days=8)
        await add("paused", uid=other, params={"retry_of_op": foreign_only})
        terminal_only = await add("failed", age_days=8)
        await add("done", params={"retry_of_op": terminal_only}, age_days=1)
        ordinary = await add("done", uid=other, age_days=8)
        young = await add("done", age_days=6)
        waiting_receipt = await add("cancelled", age_days=8)
        await pool.execute(
            "UPDATE operation_queue SET dead_letter_receipt_due_at=now(), result=NULL WHERE id=$1",
            waiting_receipt,
        )
        removed = [foreign_only, terminal_only, ordinary]
        for op_id in sources + removed + [young, waiting_receipt]:
            await log(op_id)

        deleted = await purge_week_old_operations(pool)
        remaining_logs = {row["op_id"] for row in await pool.fetch("SELECT op_id FROM operation_log")}
        assert (deleted, remaining_logs) == (len(removed), set(sources + [young, waiting_receipt]))
        left = {row["id"] for row in await pool.fetch("SELECT id FROM operation_queue")}
        assert set(sources + retries + [young, waiting_receipt]) <= left
        assert left.isdisjoint(removed)

        await pool.execute(
            "UPDATE operation_queue SET status='done', finished_at=now() WHERE id=ANY($1::bigint[])",
            retries,
        )
        assert await purge_week_old_operations(pool) == len(sources)
        assert {row["op_id"] for row in await pool.fetch("SELECT op_id FROM operation_log")} == {
            young, waiting_receipt,
        }
