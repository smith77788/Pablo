"""Exercise automatic cleanup of saved and as-yet unwritten results."""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_journal", [False, True])
async def test_automatic_cleanup_keeps_an_unwritten_receipt(
    migrated_local_dsn, keep_journal,  # noqa: F811 (pytest fixture)
):
    from services import db_maintenance

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        async def seed(*, pending, finished_days):
            oid = await pool.fetchval(
                """INSERT INTO operation_queue (
                       owner_id,op_type,status,params,created_at,started_at,
                       finished_at,dead_letter_receipt_due_at,result
                   ) VALUES (80960201,'check_accounts_health','failed','{}',
                             now()-interval '90 days',now()-interval '40 days',
                             now()-make_interval(days => $2),
                             CASE WHEN $1::boolean THEN now() ELSE NULL END,
                             CASE WHEN $1::boolean THEN NULL ELSE '{"status":"failed"}'::jsonb END)
                   RETURNING id""", pending, finished_days,
            )
            if keep_journal:
                await pool.execute(
                    """INSERT INTO operation_log(op_id,step_num,target,status,message)
                       VALUES($1,1,'synthetic-sample','ok','synthetic result')""", oid,
                )
            return oid

        waiting = await seed(pending=True, finished_days=35)
        fresh = await seed(pending=False, finished_days=1)
        expired = await seed(pending=False, finished_days=35)

        await db_maintenance.run_once(pool)
        rows = {r["id"]: r for r in await pool.fetch(
            """SELECT id,journal_pruned,result,
                      (SELECT count(*) FROM operation_log l WHERE l.op_id=q.id) AS journal_count
                 FROM operation_queue q WHERE id=ANY($1::bigint[])""",
            [waiting, fresh, expired],
        )}
        assert expired not in rows, "normal expiration must still remove settled data"
        assert waiting in rows, "cleanup removed an operation with an unwritten receipt"
        assert not rows[waiting]["journal_pruned"]
        assert rows[waiting]["journal_count"] == int(keep_journal)
        assert rows[waiting]["result"] is None
        assert fresh in rows, "creation time must not expire a recently completed result"
        assert rows[fresh]["journal_count"] == int(keep_journal)
        assert rows[fresh]["result"] is not None


@pytest.mark.asyncio
async def test_receipt_added_after_scan_keeps_journal(migrated_local_dsn):  # noqa: F811 (pytest fixture)
    from services import db_maintenance

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        oid = await pool.fetchval(
            """INSERT INTO operation_queue (owner_id,op_type,status,params,created_at,finished_at)
               VALUES(80960201,'check_accounts_health','failed','{}',
                      now()-interval '40 days',now()-interval '35 days')
               RETURNING id""",
        )
        await pool.execute(
            """INSERT INTO operation_log(op_id,step_num,target,status,message)
               VALUES($1,1,'synthetic-sample','ok','synthetic result')""", oid,
        )

        class AddReceiptAfterSelecting:
            def __getattr__(self, name):
                return getattr(pool, name)

            async def fetch(self, sql, *args):
                rows = await pool.fetch(sql, *args)
                if "WITH RECURSIVE live_chain" in sql:
                    assert [r["id"] for r in rows] == [oid]
                    await pool.execute(
                        """UPDATE operation_queue SET dead_letter_receipt_due_at=now()
                           WHERE id=$1""", oid,
                    )
                return rows

        assert await db_maintenance._prune_operation_log(AddReceiptAfterSelecting()) == (0, None)
        assert await pool.fetchval(
            "SELECT NOT journal_pruned FROM operation_queue WHERE id=$1", oid,
        )
        assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", oid) == 1
