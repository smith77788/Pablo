"""The bridge release can run next to old score writers without attesting pauses."""
import asyncpg
import pytest
from tests.test_trust_snapshot_consistency_postgres import local_test_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_bridge_off_never_marks_local_protection_but_keeps_deadline(local_test_dsn):
    from services import flood_engine, trust_engine
    from database.db import get_trusted_accounts

    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=3) as pool:
        owner=88043201
        aid=await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,trust_score,added_at)
               VALUES($1,'fixture-rollout-off','synthetic-present',TRUE,.84,NOW()) RETURNING id""",
            owner,
        )
        try:
            assert await flood_engine.apply_post_action_cooldown(pool,aid,600,"profile")
            row=await pool.fetchrow(
                "SELECT cooldown_until,trust_neutral_pause_at FROM tg_accounts WHERE id=$1",aid)
            assert row["cooldown_until"] is not None
            assert row["trust_neutral_pause_at"] is None
            await trust_engine._recalculate_scores(pool)
            assert await pool.fetchval("SELECT trust_score FROM tg_accounts WHERE id=$1",aid) == pytest.approx(.20)
            assert not await get_trusted_accounts(pool, owner)
            # An older worker may update only the score; the bridge has no
            # positive provenance it could mistake for an uneventful pause.
            await pool.execute("UPDATE tg_accounts SET trust_score=.20 WHERE id=$1",aid)
            assert await pool.fetchval("SELECT trust_neutral_pause_at FROM tg_accounts WHERE id=$1",aid) is None
            assert await pool.fetchval("SELECT cooldown_until FROM tg_accounts WHERE id=$1",aid) == row["cooldown_until"]
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2",aid,owner)


@pytest.mark.asyncio
async def test_bridge_rejects_operator_activation_and_missing_singleton(local_test_dsn):
    from database.db import SchemaMigrationError, verify_trust_pause_schema

    conn=await asyncpg.connect(local_test_dsn)
    try:
        await verify_trust_pause_schema(conn)
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("UPDATE public.trust_protective_pause_gate SET enabled_since=clock_timestamp() WHERE id=1")
        tx=conn.transaction()
        await tx.start()
        try:
            await conn.execute("DELETE FROM public.trust_protective_pause_gate WHERE id=1")
            with pytest.raises(SchemaMigrationError,match='schema_v434'):
                await verify_trust_pause_schema(conn)
        finally:
            await tx.rollback()
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_bridge_gate_contention_never_delays_real_or_protective_wait(local_test_dsn):
    import asyncio
    from services import flood_engine

    async with asyncpg.create_pool(local_test_dsn, min_size=2, max_size=3) as pool:
        owner=88043202
        aid=await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,trust_score,added_at)
               VALUES($1,'fixture-rollout-contention','synthetic-present',TRUE,.84,NOW()) RETURNING id""",
            owner,
        )
        try:
            async with pool.acquire() as lock, lock.transaction():
                await lock.fetchval("SELECT id FROM public.trust_protective_pause_gate WHERE id=1 FOR UPDATE")
                assert await asyncio.wait_for(flood_engine.apply_post_action_cooldown(pool,aid,60,"profile"),2)
                assert await asyncio.wait_for(flood_engine.apply_cooldown(
                    pool,aid,600,bump_flood_count=True,owner_id=owner),2)
                row=await pool.fetchrow("""SELECT trust_neutral_pause_at,flood_count_7d,
                    cooldown_until > NOW() + interval '9 minutes' AS paused FROM tg_accounts WHERE id=$1""",aid)
                assert row["trust_neutral_pause_at"] is None and row["flood_count_7d"] == 1 and row["paused"]
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2",aid,owner)


@pytest.mark.asyncio
async def test_bridge_upgrade_and_reapply_do_not_bless_preexisting_marker(local_test_dsn):
    from pathlib import Path
    from database import db
    from services.trust_score_view import trust_score_valid_sql

    conn = await asyncpg.connect(local_test_dsn)
    root = Path(__file__).resolve().parents[1]
    tx = conn.transaction()
    await tx.start()
    try:
        old = (root / "schema_v433_trust_neutral_pause.sql").read_text()
        bridge = (root / "schema_v434_trust_pause_bridge.sql").read_text()
        ok, _, _ = await db.apply_migration_statements(conn,db._split_sql_statements(old),"fixture v433 precursor")
        assert ok
        aid = await conn.fetchval("""INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,trust_score)
            VALUES(88043203,'fixture-bridge-upgrade','synthetic-present',TRUE,.84) RETURNING id""")
        before = await conn.fetchrow("""UPDATE tg_accounts SET
            cooldown_until=NOW()+interval '10 minutes', trust_neutral_pause_at=clock_timestamp()
            WHERE id=$1 RETURNING cooldown_until,trust_neutral_pause_at""", aid)
        assert before["trust_neutral_pause_at"] is not None
        for _ in range(2):
            ok, _, _ = await db.apply_migration_statements(conn,db._split_sql_statements(bridge),"fixture v434 upgrade")
            assert ok
            await db.verify_trust_pause_schema(conn)
            assert not await conn.fetchval(
                f"SELECT {trust_score_valid_sql('a')} FROM tg_accounts a WHERE id=$1", aid,
            )
            assert await conn.fetchval("SELECT cooldown_until FROM tg_accounts WHERE id=$1", aid)==before["cooldown_until"]
        assert not await conn.fetchval("SELECT enabled_since FROM public.trust_protective_pause_gate WHERE id=1")
    finally:
        await tx.rollback()
        await conn.close()
