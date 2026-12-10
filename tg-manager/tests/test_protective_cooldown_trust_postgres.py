"""Protective pauses block readiness, not account trust. Real platform signals still count."""
import pytest
import asyncpg
import pytest_asyncio
from tests.test_trust_snapshot_consistency_postgres import local_test_dsn  # noqa: F401


@pytest_asyncio.fixture
async def future_phase_b_only(local_test_dsn):
    """Model activation in the disposable DB; phase A cannot activate it."""
    conn = await asyncpg.connect(local_test_dsn)
    try:
        await conn.execute("""ALTER TABLE public.trust_protective_pause_gate
            DROP CONSTRAINT trust_protective_pause_gate_phase_a_off;
            UPDATE public.trust_protective_pause_gate SET enabled_since=clock_timestamp() WHERE id=1""")
        yield
    finally:
        await conn.execute("""UPDATE public.trust_protective_pause_gate SET enabled_since=NULL WHERE id=1;
            ALTER TABLE public.trust_protective_pause_gate ADD CONSTRAINT
            trust_protective_pause_gate_phase_a_off CHECK (enabled_since IS NULL)""")
        await conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "expected"), [
    ("rest", .84), ("legacy_pace_hint", .20), ("unknown", .20),
    ("platform", .20), ("restricted", .30), ("platform_after_rest", .20),
    ("unverified_prior_pause", .20), ("old_writer_same_deadline", .20),
    ("tagged_local_pace", .84), ("confirmed_floor_after_rest", .20),
    ("changed_display_reason", .84), ("new_flood_evidence_no_pause_write", .20),
    ("already_confirmed_flood_before_rest", .70),
])
async def test_trust_and_availability_are_independent(local_test_dsn, future_phase_b_only, kind, expected):
    from services import flood_engine, pace_guard, trust_engine
    from database.db import get_trusted_accounts

    owner = 87999563
    async with asyncpg.create_pool(local_test_dsn, min_size=1, max_size=2) as pool:
        aid = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,trust_score,added_at)
               VALUES($1,'fixture-protective-trust','synthetic-present',TRUE,'active',.84,NOW()) RETURNING id""",
            owner,
        )
        try:
            if kind == "unverified_prior_pause":
                await pool.execute(
                    "UPDATE tg_accounts SET cooldown_until=NOW()+interval '4 hours' WHERE id=$1", aid,
                )
            if kind == "tagged_local_pace":
                exc = pace_guard.make_flood_error(None, 59)
                assert await flood_engine.note_flood(pool, aid, exc, "profile") == 60
            elif kind == "legacy_pace_hint":
                pace_guard.mark_self_imposed(aid, 60, "синтетический тест")
                assert await flood_engine.apply_cooldown(pool, aid, 60, bump_flood_count=True, owner_id=owner)
                pace_guard.clear_self_imposed(aid)
            elif kind in {"rest", "platform_after_rest", "unverified_prior_pause",
                          "old_writer_same_deadline", "confirmed_floor_after_rest",
                          "changed_display_reason", "new_flood_evidence_no_pause_write",
                          "already_confirmed_flood_before_rest"}:
                if kind == "already_confirmed_flood_before_rest":
                    for _ in range(2):
                        assert await flood_engine.apply_cooldown(
                            pool, aid, 60, bump_flood_count=True, owner_id=owner,
                        )
                    await pool.execute(
                        "UPDATE tg_accounts SET cooldown_until=NOW()-interval '1 second' WHERE id=$1", aid,
                    )
                assert await flood_engine.apply_post_action_cooldown(pool, aid, 600, "profile")
                if kind == "platform_after_rest":
                    await flood_engine.apply_cooldown(pool, aid, 60, bump_flood_count=True, owner_id=owner)
                elif kind == "old_writer_same_deadline":
                    await pool.execute("UPDATE tg_accounts SET cooldown_until=cooldown_until WHERE id=$1", aid)
                elif kind == "changed_display_reason":
                    await pool.execute("UPDATE tg_accounts SET status_reason='readiness recalculated' WHERE id=$1", aid)
                elif kind == "new_flood_evidence_no_pause_write":
                    await pool.execute("UPDATE tg_accounts SET last_flood_at=clock_timestamp() WHERE id=$1", aid)
                elif kind == "confirmed_floor_after_rest":
                    from services import pacing_store
                    pace_guard.mark_self_imposed(aid, 60, "локальный лимит")
                    flood_engine.note_floor(aid, "fixture", 60)
                    assert await pacing_store.flush_flood_floor(pool) == 1
            else:
                assert await flood_engine.apply_cooldown(pool, aid, 600, flood=kind=="platform",
                    bump_flood_count=kind=="platform",owner_id=owner)
                if kind == "restricted":
                    await pool.execute("UPDATE tg_accounts SET acc_status='frozen' WHERE id=$1", aid)

            before = await pool.fetchrow("SELECT cooldown_until, flood_count_7d FROM tg_accounts WHERE id=$1", aid)
            assert before["cooldown_until"] is not None
            assert before["flood_count_7d"] == (2 if kind == "already_confirmed_flood_before_rest" else
                                                int(kind in {"platform", "platform_after_rest"}))
            await trust_engine._recalculate_scores(pool)
            after = await pool.fetchrow("SELECT cooldown_until,trust_score FROM tg_accounts WHERE id=$1", aid)
            assert after["cooldown_until"] == before["cooldown_until"]
            assert after["trust_score"] == pytest.approx(expected)
            assert await pool.fetchval(
                "SELECT trust_score FROM account_trust_history WHERE account_id=$1", aid,
            ) == pytest.approx(expected)
            assert all(row["id"] != aid for row in await get_trusted_accounts(pool,owner))
        finally:
            pace_guard.clear_self_imposed(aid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2", aid, owner)
