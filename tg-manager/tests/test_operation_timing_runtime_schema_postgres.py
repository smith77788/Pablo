"""The mounted timing collector's query also runs against all shipped migrations."""
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import asyncpg

from services.operation_owner_timing import read_owner_timing

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


async def test_owner_timing_query_runs_against_full_runtime_schema(migrated_local_dsn):
    assert urlsplit(migrated_local_dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    now = datetime.now(UTC)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=1) as pool:
        async with pool.acquire() as conn, conn.transaction():
            owner = 912399041
            op_id = await conn.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,
                            created_at,started_at,finished_at)
                   VALUES($1,'reclassify_channels','done','{}'::jsonb,10,$2,$3,$4)
                   RETURNING id""",
                owner, now - timedelta(seconds=15), now - timedelta(seconds=12), now - timedelta(seconds=8),
            )
            await conn.execute(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,
                            created_at,started_at,finished_at)
                   VALUES($1,'reclassify_channels','done',jsonb_build_object('retry_of_op',$2::bigint),10,$3,$4,$5)""",
                owner, op_id, now - timedelta(seconds=50), now - timedelta(seconds=15), now - timedelta(seconds=9),
            )
            report = await read_owner_timing(
                conn, owner_id=owner, authenticated_actor_id=owner,
                window_start=now - timedelta(minutes=1), window_end=now,
            )
            assert report is not None
            assert report.inventory.inspected_rows == 2
            bucket = next(item for item in report.queue_by_type if item.op_type == "reclassify_channels")
            assert bucket.excluded == {"retry_or_revive": 1}
            assert bucket.unscheduled_claim_proxy.observed == 1
            assert bucket.unscheduled_claim_proxy.p95_ms == 3000
