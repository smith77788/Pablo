"""The mounted timing collector's query also runs against all shipped migrations."""
from datetime import UTC, datetime, timedelta
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

from services.operation_owner_timing import read_owner_timing

DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="requires migrated disposable PostgreSQL")
async def test_owner_timing_query_runs_against_full_runtime_schema():
    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    now = datetime.now(UTC)
    async with asyncpg.create_pool(DSN, min_size=1, max_size=1) as pool:
        async with pool.acquire() as conn, conn.transaction():
            owner = 912399041
            op_id = await conn.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,
                            created_at,started_at,finished_at)
                   VALUES($1,'reclassify_channels','done','{}'::jsonb,10,$2,$3,$4)
                   RETURNING id""",
                owner, now - timedelta(seconds=15), now - timedelta(seconds=12), now - timedelta(seconds=8),
            )
            report = await read_owner_timing(
                conn, owner_id=owner, authenticated_actor_id=owner,
                window_start=now - timedelta(minutes=1), window_end=now,
            )
            assert report is not None
            assert report.inventory.inspected_rows == 1
            await conn.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
