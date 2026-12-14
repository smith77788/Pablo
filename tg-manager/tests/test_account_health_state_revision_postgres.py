"""Additive baseline/upgrade, revision semantics and preserved status triggers."""
import asyncio
from pathlib import Path
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)

DSN = os.getenv("INFRAGRAM_TEST_DSN")
NAME = "schema_v422_account_health_state_revision.sql"
DDL = (Path(__file__).resolve().parents[1] / NAME).read_text()


async def _connect():
    if not DSN:
        pytest.skip("requires migrated disposable PostgreSQL")
    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    return await asyncpg.connect(DSN)


@pytest.mark.asyncio
async def test_full_schema_revision_updates_and_preserves_status_trigger(migrated_local_dsn):
    conn = await asyncpg.connect(migrated_local_dsn)
    outer = conn.transaction()
    await outer.start()
    try:
        assert await conn.fetchval("SELECT status FROM schema_migrations WHERE filename=$1", NAME) == "ok"
        proxy = await conn.fetchval("""
            INSERT INTO user_proxies(owner_id, proxy_url)
            VALUES (911377042,'socks5://fixture.invalid:99') RETURNING id
        """)
        oid, outsider = 911377042, 911377043
        account = await conn.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,acc_status,is_active)
            VALUES($1,'fixture-health-revision','placeholder-session-a','active',TRUE)
            RETURNING id
        """, oid)
        get = lambda: conn.fetchval("SELECT health_state_revision FROM tg_accounts WHERE id=$1", account)
        assert await get() == 0
        assert await conn.fetchval("""
            UPDATE tg_accounts SET in_operation=TRUE, op_lease_owner='fixture-lease',
                op_lease_until=clock_timestamp(), is_premium=FALSE, has_photo=FALSE,
                profile_checked_at=clock_timestamp(), last_used=clock_timestamp()
            WHERE id=$1 RETURNING health_state_revision
        """, account) == 0
        assert await conn.fetchval("""
            UPDATE tg_accounts SET health_state_revision=7,is_active=is_active,session_str=session_str
            WHERE id=$1 RETURNING health_state_revision
        """, account) == 0
        # Shield pause and its eventual removal both count (detects ABA).
        for revision, sql, args in [
            (1, "is_active=FALSE", ()),
            (2, "is_active=TRUE", ()),
            (3, "session_str='placeholder-session-b',session_fp='fixture-session-identity'", ()),
            (4, "tg_user_id=771337041", ()),
            (5, "api_id=1771", ()),
            (6, "proxy_id=$2", (proxy,)),
            (7, "shield_paused_until=clock_timestamp()", ()),
            (8, "shield_paused_until=NULL", ()),
            (9, "cooldown_until=clock_timestamp()", ()),
            (10, "status_reason='fixture reason'", ()),
            (11, "status_checked_at=clock_timestamp()", ()),
            (12, "acc_status='frozen',health_state_revision=-1", ()),
            (13, "owner_id=$2", (outsider,)),
        ]:
            assert await conn.fetchval(
                f"UPDATE tg_accounts SET {sql} WHERE id=$1 RETURNING health_state_revision",
                account, *args,
            ) == revision
        assert [tuple(row) for row in await conn.fetch("""
            SELECT old_status,new_status FROM account_status_events WHERE acc_id=$1
        """, account)] == [("active", "frozen")]
        for expected_owner, expected_rev in ((oid, 13), (outsider, 12), (outsider, 0)):
            assert await conn.execute("""
                UPDATE tg_accounts SET acc_status='active'
                WHERE id=$1 AND owner_id=$2 AND health_state_revision=$3
            """, account, expected_owner, expected_rev) == "UPDATE 0"
        assert await conn.fetchval("""
            UPDATE tg_accounts SET acc_status='active'
            WHERE id=$1 AND owner_id=$2 AND health_state_revision=$3
            RETURNING health_state_revision
        """, account, outsider, 13) == 14
        async with conn.transaction():
            await conn.execute(DDL)   # repeat unchanged DDL over a live revision
            assert await get() == 14
            assert await conn.fetchval("""
                SELECT count(*) FROM pg_trigger
                 WHERE tgrelid='tg_accounts'::regclass
                   AND tgname='trg_advance_account_health_state_revision'
            """) == 1
        rollback = conn.transaction()
        await rollback.start()
        await conn.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", account)
        assert await get() == 15
        await rollback.rollback()
        assert await get() == 14
    finally:
        await outer.rollback()
        await conn.close()


@pytest.mark.asyncio
async def test_additive_migration_preserves_preexisting_rows_and_can_rollback_atomically():
    conn = await _connect()
    outer = conn.transaction()
    await outer.start()
    try:
        await conn.execute("""
            CREATE SCHEMA fixture_health_upgrade;
            SET LOCAL search_path = fixture_health_upgrade, public;
            CREATE TABLE tg_accounts (
                id integer PRIMARY KEY, owner_id bigint, tg_user_id bigint,
                session_str text, session_fp text, api_id bigint, is_active boolean,
                acc_status text, status_reason text, status_checked_at timestamptz,
                proxy_id integer, shield_paused_until timestamptz, cooldown_until timestamptz
            );
            INSERT INTO tg_accounts(id,owner_id,session_str,is_active,acc_status)
            VALUES (71,8123,'placeholder-legacy',NULL,'active');
        """)
        trial = conn.transaction()
        await trial.start()
        await conn.execute(DDL)
        assert tuple(await conn.fetchrow("""
            SELECT id,owner_id,is_active,acc_status,health_state_revision FROM tg_accounts
        """)) == (71, 8123, None, "active", 0)
        assert await conn.fetchval("""
            UPDATE tg_accounts SET is_active=FALSE WHERE id=71 RETURNING health_state_revision
        """) == 1
        await trial.rollback()
        assert await conn.fetchval("""
            SELECT to_regprocedure('fixture_health_upgrade._advance_account_health_state_revision()')
        """) is None
        assert await conn.fetchval("""
            SELECT count(*) FROM pg_attribute
             WHERE attrelid='fixture_health_upgrade.tg_accounts'::regclass
               AND attname='health_state_revision' AND NOT attisdropped
        """) == 0
        assert await conn.fetchval("SELECT is_active FROM tg_accounts") is None
        await conn.execute(DDL)
        assert await conn.fetchval("SELECT health_state_revision FROM tg_accounts") == 0
    finally:
        await outer.rollback()
        await conn.close()


@pytest.mark.asyncio
async def test_pending_conditional_write_rechecks_after_owner_update_commits(migrated_local_dsn):
    first = await asyncpg.connect(migrated_local_dsn)
    try:
        second = await asyncpg.connect(migrated_local_dsn)
    except BaseException:
        await first.close()
        raise
    account = None
    writer = None
    change = None
    try:
        account = await first.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES(911377049,'fixture-concurrent-revision','placeholder-a',TRUE)
            RETURNING id
        """)
        pid = await second.fetchval("SELECT pg_backend_pid()")
        observed = await second.fetchval(
            "SELECT health_state_revision FROM tg_accounts WHERE id=$1", account)
        assert observed == 0
        change = first.transaction()
        await change.start()
        await first.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", account)
        writer = asyncio.create_task(second.execute("""
            UPDATE tg_accounts SET is_active=TRUE, status_reason='late fixture'
            WHERE id=$1 AND owner_id=911377049 AND health_state_revision=$2
        """, account, observed))
        async with asyncio.timeout(4):
            while not await first.fetchval(
                "SELECT wait_event_type='Lock' FROM pg_stat_activity WHERE pid=$1", pid
            ):
                await asyncio.sleep(0.01)
        await change.commit()
        change = None
        assert await writer == "UPDATE 0"
        assert tuple(await first.fetchrow("""
            SELECT is_active,status_reason,health_state_revision FROM tg_accounts WHERE id=$1
        """, account)) == (False, None, 1)
    finally:
        if change is not None:
            await change.rollback()
        if writer is not None and not writer.done():
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)
        if account is not None:
            await first.execute("DELETE FROM tg_accounts WHERE id=$1", account)
        await second.close()
        await first.close()
