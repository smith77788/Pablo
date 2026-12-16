"""Owner pause/approval is not a failed or new attempt when the worker stops."""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", ["startup", "watchdog"])
@pytest.mark.parametrize(("pause", "approval", "status"), [
    (True, False, "paused"),
    (False, True, "waiting_approval"),
    (True, True, "waiting_approval"),
])
@pytest.mark.parametrize("exhausted", [False, True])
async def test_stale_health_respects_owner_intent(
    migrated_local_dsn, monkeypatch, repair, pause, approval, status, exhausted,
):
    from services import op_worker as ow

    monkeypatch.setattr(ow, "sharded_mode", lambda: False)
    sent = []

    async def record_terminal(_pool, row, **_kwargs):
        sent.append(row["id"])

    monkeypatch.setattr(ow, "_finish_poisoned_op", record_terminal)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        count = ow._MAX_REVIVES if exhausted else 0
        op = await pool.fetchval(
            """INSERT INTO operation_queue
                 (owner_id, op_type, status, params, result, total_items, done_items,
                  started_at, claimed_by, pause_requested, requires_approval,
                  revive_count, revive_mark, revive_total, acct_wait_since, last_error)
                 VALUES (901, 'check_accounts_health', 'running', '{}'::jsonb,
                         '{"retained":true}'::jsonb, 7, 2,
                         now()-interval '2 days', 'stopped-test-worker', $1, $2,
                         $3, 1, 2, now()-interval '2 days', 'first warning')
                 RETURNING id""", pause, approval, count,
        )
        control = await pool.fetchval(
            """INSERT INTO operation_queue
                 (owner_id, op_type, status, params, started_at, total_items, done_items)
                 VALUES (902, 'check_accounts_health', 'running', '{}'::jsonb,
                         now()-interval '2 days', 7, 2) RETURNING id"""
        )
        runner = ow._reset_stale_running if repair == "startup" else ow._watchdog_stale
        await runner(pool)
        actual = await pool.fetchrow(
            """SELECT status, done_items, revive_count, revive_mark, revive_total,
                      started_at, claimed_by, acct_wait_since, last_error,
                      result->>'retained' AS receipt, finished_at
               FROM operation_queue WHERE id=$1""", op,
        )
        assert tuple(actual.values()) == (
            status, 2, count, 1, 2, None, None, None, "first warning", "true", None,
        )
        assert sent == []
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", control) == "pending"
        await runner(pool)
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op) == status


@pytest.mark.asyncio
async def test_combined_owner_intent_stays_actionable(migrated_local_dsn, monkeypatch):
    from services import op_owner_controls as controls
    from services import op_worker as ow

    monkeypatch.setattr(ow, "sharded_mode", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        op = await pool.fetchval(
            """INSERT INTO operation_queue
                 (owner_id, op_type, status, params, total_items, done_items,
                  started_at, claimed_by, pause_requested, requires_approval, scheduled_for)
                 VALUES (901, 'check_accounts_health', 'running', '{}'::jsonb, 7, 2,
                         now()-interval '2 days', 'stopped-test-worker', TRUE, TRUE,
                         now()+interval '1 hour')
                 RETURNING id"""
        )
        await ow._reset_stale_running(pool)
        assert not (await controls.approve(pool, op, 902))[0]
        assert (await controls.approve(pool, op, 901))[0]
        row = await pool.fetchrow(
            """SELECT status,pause_requested,requires_approval,scheduled_for > now(),done_items
                FROM operation_queue WHERE id=$1""", op,
        )
        assert tuple(row.values()) == ("pending", True, False, True, 2)
        # Neither the regular selection nor the owner hint may claim this row.
        # The regular poll safely applies the outstanding owner pause.
        monkeypatch.setattr(ow, "_shutting_down", False)
        await ow._process_pending(pool, None)
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op) == "paused"
        assert (await controls.resume(pool, op, 901))[0]
        row = await pool.fetchrow(
            """SELECT status,pause_requested,requires_approval,scheduled_for > now(),done_items
                FROM operation_queue WHERE id=$1""", op,
        )
        assert tuple(row.values()) == ("pending", False, False, True, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", ["startup", "watchdog"])
async def test_pause_during_sweep_is_not_poisoned_or_requeued(migrated_local_dsn, monkeypatch, repair):
    from services import op_worker as ow
    monkeypatch.setattr(ow, "sharded_mode", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        op = await pool.fetchval(
            """INSERT INTO operation_queue
                 (owner_id, op_type, status, params, total_items, done_items,
                  started_at, claimed_by, revive_count)
                 VALUES (901, 'check_accounts_health', 'running', '{}'::jsonb, 7, 2,
                         now()-interval '2 days', 'stopped-test-worker', $1)
                 RETURNING id""", ow._MAX_REVIVES
        )

        class PauseAfterPark:
            def __getattr__(self, name):
                return getattr(pool, name)

            async def execute(self, query, *args, **kwargs):
                result = await pool.execute(query, *args, **kwargs)
                if query.startswith(ow._PARK_STALE_HEALTH_SQL):
                    await pool.execute("UPDATE operation_queue SET pause_requested=TRUE WHERE id=$1", op)
                return result

        runner = ow._reset_stale_running if repair == "startup" else ow._watchdog_stale
        await runner(PauseAfterPark())
        row = await pool.fetchrow("SELECT status, done_items, revive_count FROM operation_queue WHERE id=$1", op)
        assert tuple(row.values()) == ("running", 2, ow._MAX_REVIVES)
        await runner(pool)
        row = await pool.fetchrow("SELECT status, done_items, revive_count FROM operation_queue WHERE id=$1", op)
        assert tuple(row.values()) == ("paused", 2, ow._MAX_REVIVES)


@pytest.mark.asyncio
async def test_locked_health_does_not_stall_unrelated_watchdog_recovery(migrated_local_dsn, monkeypatch):
    import asyncio

    from services import op_worker as ow
    monkeypatch.setattr(ow, "sharded_mode", lambda: False)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        op, control = await pool.fetch(
            """INSERT INTO operation_queue
                 (owner_id, op_type, status, params, started_at, pause_requested)
                 VALUES (901, 'check_accounts_health', 'running', '{}'::jsonb, now()-interval '2 days', TRUE),
                        (902, 'check_accounts_health', 'running', '{}'::jsonb, now()-interval '2 days', FALSE)
                 RETURNING id"""
        )
        runner = ow._watchdog_stale
        async with pool.acquire() as holding, holding.transaction():
            await holding.fetchval("SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", op["id"])
            await asyncio.wait_for(runner(pool), timeout=2)
            assert await holding.fetchval("SELECT status FROM operation_queue WHERE id=$1", op["id"]) == "running"
            assert await holding.fetchval("SELECT status FROM operation_queue WHERE id=$1", control["id"]) == "pending"
        await runner(pool)
        assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op["id"]) == "paused"


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", ["startup", "watchdog"])
async def test_live_foreign_health_claim_is_left_alone(migrated_local_dsn, monkeypatch, repair):
    from services import op_worker as ow
    monkeypatch.setattr(ow, "sharded_mode", lambda: True)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        await ow._rguard.beat(pool, "present-other-worker", "worker")
        op, control = await pool.fetch(
            """INSERT INTO operation_queue
                 (owner_id, op_type, status, params, started_at, pause_requested, claimed_by)
                 VALUES (901, 'check_accounts_health', 'running', '{}'::jsonb,
                         now()-interval '2 days', TRUE, 'present-other-worker'),
                        (902, 'check_accounts_health', 'running', '{}'::jsonb,
                         now()-interval '2 days', TRUE, 'absent-other-worker')
                 RETURNING id"""
        )
        runner = ow._reset_stale_running if repair == "startup" else ow._watchdog_stale
        await runner(pool)
        rows = await pool.fetch("SELECT status, claimed_by FROM operation_queue WHERE id=ANY($1) ORDER BY id",
                                [op["id"], control["id"]])
        assert [tuple(r.values()) for r in rows] == [("running", "present-other-worker"), ("paused", None)]
