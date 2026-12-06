"""A stale listener must not write after losing its live account scope."""
import asyncio
import os

import asyncpg
import pytest

from services import unified_inbox


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="requires isolated PG")
async def test_crm_fleet_ingress_requires_current_owner_and_active_listener():
    owner, different_owner = 513490201, 513490202
    db = await asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=2, max_size=4)
    account = await db.fetchval(
        "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,listener_enabled,acc_status) "
        "VALUES($1,'fixture-crm-company','no-session',true,true,'active') RETURNING id", owner,
    )
    peer = {"peer_user_id": 91}
    try:
        assert not await unified_inbox.record_incoming(db, different_owner, account, peer, 1, "synthetic")
        assert await unified_inbox.record_incoming(db, owner, account, peer, 1, "synthetic")
        assert not await unified_inbox.record_incoming(db, owner, account, peer, 1, "synthetic")

        # A setting change already in progress must win, not be read from a stale snapshot.
        async with db.acquire() as conn:
            async with conn.transaction():
                await conn.execute("UPDATE tg_accounts SET listener_enabled=false WHERE id=$1", account)
                pending = asyncio.create_task(
                    unified_inbox.record_incoming(db, owner, account, peer, 2, "synthetic"))
                for _ in range(50):
                    if await conn.fetchval("""
                        SELECT EXISTS(
                          SELECT 1 FROM pg_stat_activity p WHERE pg_backend_pid() = ANY(pg_blocking_pids(p.pid))
                          AND p.query LIKE '%INSERT INTO inbox_messages%')
                    """):
                        break
                    await asyncio.sleep(0.02)
                else:
                    pytest.fail("fixture did not observe the incoming row waiting for scope lock")
            assert not await asyncio.wait_for(pending, timeout=3)
        assert await db.fetchval("SELECT count(*) FROM inbox_messages WHERE account_id=$1", account) == 1
    finally:
        await db.execute("DELETE FROM inbox_messages WHERE account_id=$1", account)
        await db.execute("DELETE FROM tg_accounts WHERE id=$1", account)
        await db.close()
