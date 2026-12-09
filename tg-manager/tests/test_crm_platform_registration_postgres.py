"""Only an actual first registration may produce a platform notification."""
import asyncio
import os

import asyncpg
import pytest

from database import db


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="requires isolated PostgreSQL")
async def test_exactly_one_async_registration_reports_created():
    uid = 519017681
    src = await asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=2, max_size=8)
    try:
        await src.execute("DELETE FROM platform_users WHERE user_id=$1", uid)
        results = await asyncio.gather(
            *(db.register_or_update_user(src, uid, "fixture_no_user", "Synthetic") for _ in range(24))
        )
        assert results.count(True) == 1
        assert results.count(False) == 23
        assert await src.fetchval("SELECT COUNT(*) FROM platform_users WHERE user_id=$1", uid) == 1
        trial = await src.fetchval("SELECT trial_started_at FROM platform_users WHERE user_id=$1", uid)
        assert trial is not None
        assert await db.register_or_update_user(src, uid, None, "New synthetic name") is False
        row = await src.fetchrow("SELECT username, first_name, trial_started_at FROM platform_users WHERE user_id=$1", uid)
        assert tuple(row) == ("fixture_no_user", "New synthetic name", trial)
    finally:
        await src.execute("DELETE FROM platform_users WHERE user_id=$1", uid)
        await src.close()
