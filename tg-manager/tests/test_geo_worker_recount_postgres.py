"""Recovered Geo progress comes from durable target outcomes, not this attempt."""
import asyncio
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")


def test_geo_finished_recovery_reports_history_without_any_remote_call(monkeypatch):
    from services import account_manager, op_worker, resource_selector

    denied = AsyncMock(side_effect=AssertionError("remote operation is forbidden"))
    monkeypatch.setattr(account_manager, "create_channel", denied)
    monkeypatch.setattr(resource_selector, "select_all_active", denied)
    owner = 9123992

    async def run():
        async with asyncpg.create_pool(DSN) as pool:
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)", owner)
            try:
                plan = await pool.fetchval("""
                    INSERT INTO global_presence_plans(owner_id,asset_type,name_pattern,status)
                    VALUES($1,'channel','Synthetic recovery','running') RETURNING id
                """, owner)
                op = await pool.fetchval("""
                    INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items)
                    VALUES($1,'global_presence_channel','running',3,0) RETURNING id
                """, owner)
                await pool.execute("""
                    INSERT INTO global_presence_targets(plan_id,asset_type,planned_name,status,result_asset_id)
                    VALUES($1,'channel','already complete','done',10001),
                          ($1,'channel','receipt survived before crash','running',10002),
                          ($1,'channel','failed before recovery','failed',NULL)
                """, plan)
                for _ in range(2):
                    outcome = await op_worker._exec_global_presence_channel(pool, None, op, owner, {"plan_id": plan})
                    assert (outcome["status"], outcome["created"], outcome["failed"]) == ("partial", 2, 1)
                    row = await pool.fetchrow("SELECT total_items,done_items FROM operation_queue WHERE id=$1", op)
                    assert tuple(row) == (3, 3)
                    assert await pool.fetchval("SELECT status FROM global_presence_plans WHERE id=$1", plan) == "partial"
                denied.assert_not_awaited()
                # An account lease conflict must be returned with prior
                # target counts intact, without calling the remote executor.
                monkeypatch.setattr(resource_selector, "select_all_active", AsyncMock(return_value=[{"id": 41}]))
                monkeypatch.setattr(op_worker, "try_claim_accounts", AsyncMock(return_value=[]))
                await pool.execute("""
                    INSERT INTO global_presence_targets(plan_id,asset_type,planned_name,status,selected_account_id)
                    VALUES($1,'channel','not sent','pending',41)
                """, plan)
                await pool.execute("UPDATE operation_queue SET total_items=4,done_items=0 WHERE id=$1", op)
                busy = await op_worker._exec_global_presence_channel(pool, None, op, owner, {"plan_id": plan})
                assert busy["status"] == "requeue"
                row = await pool.fetchrow("SELECT total_items,done_items FROM operation_queue WHERE id=$1", op)
                assert tuple(row) == (4, 3)
                denied.assert_not_awaited()
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM global_presence_plans WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM platform_users WHERE user_id=$1", owner)

    asyncio.run(run())


@pytest.mark.parametrize(("op_type", "expected"), [("global_presence_channel", 1), ("global_presence_group", 0)])
async def test_busy_requeue_preserves_only_durable_channel_progress(op_type, expected):
    from urllib.parse import urlsplit
    from services import op_worker

    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    owner = 9123979
    async with asyncpg.create_pool(DSN, min_size=1) as pool:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute("INSERT INTO platform_users(user_id) VALUES($1)", owner)
            op_id = await conn.fetchval(
                """INSERT INTO operation_queue(owner_id, op_type, status, params, total_items,
                                               done_items, label, started_at)
                   VALUES($2,$1,'running','{}'::jsonb,25,1,'synthetic test',now())
                   RETURNING id""", op_type, owner,
            )
            await op_worker._requeue_op_no_accounts(conn, op_id, reason="synthetic lease wait")
            row = await conn.fetchrow(
                "SELECT status,done_items,total_items,acct_wait_since IS NOT NULL AS clock "
                "FROM operation_queue WHERE id=$1", op_id,
            )
            assert tuple(row) == ("pending", expected, 25, True)
            await conn.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
            await conn.execute("DELETE FROM platform_users WHERE user_id=$1", owner)
