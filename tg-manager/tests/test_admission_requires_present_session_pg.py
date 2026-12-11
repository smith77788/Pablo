"""A disconnected row must not occupy a slot ahead of usable owned sessions."""
import os
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.fixture
def local_test_dsn():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    return dsn


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["bulk", "ranked"])
async def test_old_and_new_owner_admission_ignores_blank_sessions(local_test_dsn, mode):
    from services import flood_engine, resource_selector

    old_owner, new_owner = 87999311, 87999312
    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=3) as pool:
        # Only call admission, never a Telegram client or enqueue/dispatch.
        async def fixture(owner, label, session, trust, *, cooling=False, status="active"):
            return await pool.fetchval(
                """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,trust_score,cooldown_until)
                   VALUES($1,$2,$3,TRUE,$4,$5,CASE WHEN $6 THEN NOW()+interval '1 hour' END)
                   RETURNING id""",
                owner,label,session,status,trust,cooling,
            )
        try:
            old = await fixture(old_owner,"fixture-admit-old","synthetic-old",.84)
            new = await fixture(new_owner,"fixture-admit-new","synthetic-new",.84)
            for i in range(12):
                await fixture(old_owner, f"fixture-blank-{i}", ["", " ", "\t\r\n"][i%3], 1.0)
            await fixture(new_owner,"fixture-admit-still-paused","synthetic-cooling",1.0,cooling=True)
            await fixture(new_owner,"fixture-admit-frozen","synthetic-frozen",1.0,status="frozen")
            if mode == "bulk":
                assert [r["id"] for r in await resource_selector.select_all_active(pool,old_owner)] == [old]
                assert [r["id"] for r in await resource_selector.select_all_active(pool,new_owner)] == [new]
                assert not await resource_selector.select_all_active(pool,old_owner,include_ids=[new])
                assert not await resource_selector.select_all_active(pool,old_owner,include_ids=[])
            else:
                assert (await flood_engine.get_best_account(pool,old_owner))["id"] == old
                assert (await flood_engine.get_best_account(pool,new_owner))["id"] == new
                assert await flood_engine.get_best_account(pool,old_owner,exclude_ids=[old]) is None
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=ANY($1::bigint[])",[old_owner,new_owner])
