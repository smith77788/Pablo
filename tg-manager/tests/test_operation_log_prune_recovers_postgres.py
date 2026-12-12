"""Interrupted cleanup must resume without reopening or losing results."""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


async def _seed(pool, *, marked=False, recent=False, running=False, parent=None):
    oid = await pool.fetchval(
        """INSERT INTO operation_queue (
               owner_id, op_type, status, params, created_at, started_at,
               finished_at, journal_pruned, result
           ) VALUES (
               80960301, 'check_accounts_health', $1, jsonb_strip_nulls(
                   jsonb_build_object('retry_of_op', $2::bigint)),
               now()-interval '45 days', now()-interval '41 days',
               CASE WHEN $1='running' THEN NULL ELSE
                   now()-make_interval(days=>$3) END, $4,
               CASE WHEN $1='running' THEN NULL ELSE '{"ok":1,"failed":1}'::jsonb END
           ) RETURNING id""",
        "running" if running else "partial", parent, 1 if recent else 40, marked,
    )
    await pool.execute(
        """INSERT INTO operation_log(op_id,step_num,target,status,message)
           VALUES($1,1,'synthetic health sample','ok','synthetic result')""", oid,
    )
    return oid


@pytest.mark.asyncio
async def test_second_pass_resumes_marked_journal_after_delete_failure(
    migrated_local_dsn, monkeypatch,  # noqa: F811 (pytest fixture)
):
    from services import db_maintenance as maintenance

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        oid = await _seed(pool)
        failure = RuntimeError("interrupted after marker")
        original = maintenance._prune_batched

        async def interrupt(_pool, table, _where, *args):
            assert table == "operation_log" and args == ([oid],)
            return 0, failure

        with monkeypatch.context() as mp:
            mp.setattr(maintenance, "_prune_batched", interrupt)
            assert await maintenance._prune_operation_log(pool) == (0, failure)

        marked = await pool.fetchval("SELECT journal_pruned FROM operation_queue WHERE id=$1", oid)
        assert marked is True
        assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", oid) == 1
        assert maintenance._prune_batched is original

        assert await maintenance._prune_operation_log(pool) == (1, None)
        assert await maintenance._prune_operation_log(pool) == (0, None)
        assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", oid) == 0
        row = await pool.fetchrow(
            "SELECT status, journal_pruned, result->>'ok' AS ok FROM operation_queue WHERE id=$1",
            oid,
        )
        assert tuple(row.values()) == ("partial", True, "1")


@pytest.mark.asyncio
async def test_resumed_cleanup_keeps_recent_active_retry_and_pending_result_journals(
    migrated_local_dsn,  # noqa: F811 (pytest fixture)
):
    from services import db_maintenance as maintenance

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        fresh = await _seed(pool, marked=True, recent=True)
        parent = await _seed(pool, marked=True)
        child = await _seed(pool, running=True, parent=parent)
        pending = await _seed(pool, marked=True)
        await pool.execute(
            """UPDATE operation_queue SET result=NULL, dead_letter_receipt_due_at=now()
               WHERE id=$1""", pending,
        )
        assert await maintenance._prune_operation_log(pool) == (0, None)
        survivors = await pool.fetch(
            "SELECT op_id FROM operation_log WHERE op_id=ANY($1::bigint[])",
            [fresh, parent, child, pending],
        )
        assert {r["op_id"] for r in survivors} == {fresh, parent, child, pending}
