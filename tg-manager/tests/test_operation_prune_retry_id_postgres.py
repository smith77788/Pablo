"""Unrepresentable retry references must not abort PostgreSQL journal maintenance."""
import json

import asyncpg
import pytest

from tests import isolated_migrated_pg

migrated_local_dsn = isolated_migrated_pg.migrated_local_dsn


async def _operation(pool, status, parent=None, op_id=None):
    return await pool.fetchval(
        """INSERT INTO operation_queue(id,owner_id,op_type,status,params,created_at,finished_at)
           VALUES (COALESCE($3::integer,nextval('operation_queue_id_seq')::integer),
                   9724512,'check_accounts_health',$1,$2,
                   now() - interval '45 days', now() - interval '40 days')
           RETURNING id""",
        status, json.dumps({"retry_of_op": parent}) if parent is not None else "{}", op_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("nested, malformed", [
    (False, 9223372036854775808),
    (True, "9" * 1000),
])
async def test_bad_reference_does_not_block_prune_or_drop_valid_receipt(migrated_local_dsn, nested, malformed):
    from services import db_maintenance

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        ordinary = await _operation(pool, "done")
        ancestor = await _operation(pool, "partial", op_id=2147483647)
        for op in (ordinary, ancestor):
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status) VALUES($1,1,'fixture','ok')", op,
            )
        # Legacy links with leading zeroes were readable before and must remain protected.
        await _operation(pool, "running", "0" * 60 + str(ancestor))
        if nested:
            intermediate = await _operation(pool, "partial", malformed)
            await _operation(pool, "running", intermediate)
        else:
            await _operation(pool, "running", malformed)

        assert await db_maintenance._prune_operation_log(pool) == (1, None)
        rows = await pool.fetch(
            """SELECT id,journal_pruned,(SELECT count(*) FROM operation_log WHERE op_id=q.id) AS receipts
               FROM operation_queue q WHERE id=ANY($1::integer[]) ORDER BY id""",
            [ordinary, ancestor],
        )
        assert [tuple(r) for r in rows] == [(ordinary, True, 0), (ancestor, False, 1)]
