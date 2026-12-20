"""Database-only admission at the previous single-reservation memory boundary."""
import asyncio
import os
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [2048, 2049])
async def test_free_batch_is_not_rejected_as_busy(monkeypatch, size):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: False)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        fixture = await pool.fetch("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            SELECT 9718510,'fixture-op-batch-'||i,'synthetic',TRUE
              FROM generate_series(1,$1::int) i
            RETURNING id
        """, size)
        requested = [{"id": row["id"]} for row in fixture]
        ids = {row["id"] for row in requested}
        previous = w._db_pool
        op_id = 9871210
        w.init_op_worker_pool(pool)
        try:
            got = await w._claim_available_accounts(op_id, requested)
            assert {row["id"] for row in got} == ids, f"admitted {len(got)} of {size} free accounts"
            assert await pool.fetchval("""
                SELECT count(*) FROM tg_accounts
                 WHERE id=ANY($1::int[]) AND op_lease_owner=$2
            """, list(ids), w._WORKER_ID) == size
        finally:
            await w.release_operation_accounts(op_id)
            w._claim_ledger.pop(op_id, None)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", list(ids))
            w.init_op_worker_pool(previous)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", ["none", "task", "owner", "owner_before_watchdog", "reclaimed", "late_pause"])
async def test_capacity_waiter_can_cancel_without_reserving(monkeypatch, cancel):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w, operation_bus
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: False)
    monkeypatch.setattr(w, "_MAX_EXCLUSIVE_PROVISIONALS", 1)
    monkeypatch.setattr(w, "_CANCEL_HARD_STOP_S", 0)
    monkeypatch.setattr(w, "_PROVISIONAL_CAPACITY_POLL_S", 0.01)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        fixtures = await pool.fetch("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES(9718511,'fixture-budget-first','synthetic',TRUE),
                  (9718511,'fixture-budget-second','synthetic',TRUE)
            RETURNING id
        """)
        first, second = [row["id"] for row in fixtures]
        previous = w._db_pool
        w.init_op_worker_pool(pool)
        entered, resolve = asyncio.Event(), asyncio.Event()
        real_claim = w._db_claim

        async def slow_first(ids, **kwargs):
            if ids == [first]:
                entered.set()
                await resolve.wait()
            return await real_claim(ids, **kwargs)

        monkeypatch.setattr(w, "_db_claim", slow_first)
        first_claim = asyncio.create_task(w._claim_available_accounts(9871211, [{"id": first}]))
        second_claim = None
        dispatch = dict(await pool.fetchrow("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,started_at,claimed_by)
            VALUES(9718511,'fleet_health','running','{}',now(),$1)
            RETURNING id, owner_id, started_at AS dispatch_claimed_at
        """, w._WORKER_ID))
        op_id = dispatch["id"]
        receipt = []

        async def run_claim(_pool, _bot, row):
            receipt.extend(await w._claim_available_accounts(row["id"], [{"id": second}]))

        monkeypatch.setattr(w, "_run_op_task", run_claim)
        interrupt_tasks = []
        try:
            await asyncio.wait_for(entered.wait(), 1)
            second_claim = asyncio.create_task(
                w._run_op_task_guarded(pool, None, dispatch), name=f"op:{op_id}",
            )
            w._active_op_ids.add(op_id)
            w._active_op_tasks.add(second_claim)
            await asyncio.sleep(0.05)
            assert not second_claim.done()
            assert second not in w._accounts_in_use
            assert not await pool.fetchval("SELECT in_operation FROM tg_accounts WHERE id=$1", second)
            if cancel == "owner":
                assert await operation_bus.cancel(pool, op_id, 9718511)
                assert await w._enforce_owner_stops(pool) == {"cancel": [op_id]}
                interrupt_tasks = list(w._owner_interrupt_tasks)
                assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id) == "cancelled"
            elif cancel == "owner_before_watchdog":
                assert await operation_bus.cancel(pool, op_id, 9718511)
            elif cancel == "task":
                second_claim.cancel()
            elif cancel == "late_pause":
                await pool.execute("UPDATE operation_queue SET pause_requested=TRUE WHERE id=$1", op_id)
            elif cancel == "reclaimed":
                await pool.execute("""
                    UPDATE operation_queue SET started_at=now()+interval '1 second' WHERE id=$1
                """, op_id)
            if cancel in {"owner", "task"}:
                with pytest.raises(asyncio.CancelledError):
                    await second_claim
            resolve.set()
            assert await asyncio.wait_for(first_claim, 2) == [{"id": first}]
            if cancel not in {"owner", "task"}:
                await asyncio.wait_for(second_claim, 2)
            if cancel != "none":
                assert receipt == []
                assert not await pool.fetchval("SELECT in_operation FROM tg_accounts WHERE id=$1", second)
            else:
                assert receipt == [{"id": second}]
        finally:
            resolve.set()
            pending = [task for task in (first_claim, second_claim) if task is not None]
            await asyncio.gather(*pending, return_exceptions=True)
            await w.release_operation_accounts(9871211)
            await asyncio.gather(*interrupt_tasks)
            w._active_op_ids.discard(op_id)
            w._active_op_tasks.discard(second_claim)
            await w.release_operation_accounts(op_id)
            w._claim_ledger.pop(9871211, None)
            w._claim_ledger.pop(op_id, None)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", [first, second])
            w.init_op_worker_pool(previous)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry,shared", [("batch", False), ("batch", True),
                                          ("direct", False), ("direct", True)])
@pytest.mark.parametrize("decision", [
    "cancel", "reclaim", "continue", "pause", "approval", "future", "restart", "stop_last",
    "legacy_continue", "legacy_pause", "mismatched_context",
])
async def test_background_wait_respects_durable_dispatch(monkeypatch, entry, shared, decision):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w, operation_bus
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: shared)
    monkeypatch.setattr(w, "_BG_HOLD_POLL_S", 0.01)
    monkeypatch.setattr(w, "_BG_HOLD_WAIT_S", 2.0)
    owner = 9718512
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        # Хвостовые running прошлых тестов и слоты реестра: claim уходил в [].
        await pool.execute(
            "DELETE FROM operation_queue WHERE owner_id=$1 AND status IN "
            "('pending','running','paused')", owner)
        w._active_op_ids.clear()
        w._active_op_tasks.clear()
        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES($1,'fixture-background-fence','synthetic',TRUE) RETURNING id
        """, owner)
        dispatch = await pool.fetchrow("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,started_at,claimed_by)
            VALUES($1,'fleet_health','running','{}',now(),$2) RETURNING id,started_at
        """, owner, w._WORKER_ID)
        op_id = dispatch["id"]
        previous = w._db_pool
        w.init_op_worker_pool(pool)
        waiting = asyncio.Event()
        note = w._note_op_demand

        def mark_demand(ids):
            note(ids)
            waiting.set()

        monkeypatch.setattr(w, "_note_op_demand", mark_demand)

        async def claim():
            token = w._current_op.set(op_id)
            bound_id = op_id + 1 if decision == "mismatched_context" else op_id
            attempt = w._current_dispatch_attempt.set(
                None if decision.startswith("legacy_") else
                (bound_id, owner, w._WORKER_ID, dispatch["started_at"]),
            )
            try:
                if entry == "direct":
                    return await w.try_claim_accounts([aid])
                rows = await w._claim_available_accounts(op_id, [{"id": aid}])
                return [row["id"] for row in rows]
            finally:
                w._current_dispatch_attempt.reset(attempt)
                w._current_op.reset(token)

        task = None
        try:
            assert await w.try_claim_account(aid)
            task = asyncio.create_task(claim())
            await asyncio.wait_for(waiting.wait(), 1)
            assert not task.done()
            if decision == "cancel":
                assert await operation_bus.cancel(pool, op_id, owner)
            elif decision == "reclaim":
                await pool.execute("""
                    UPDATE operation_queue SET started_at=started_at+interval '1 second'
                     WHERE id=$1
                """, op_id)
            elif decision in {"pause", "legacy_pause"}:
                await pool.execute("UPDATE operation_queue SET pause_requested=TRUE WHERE id=$1", op_id)
            elif decision == "approval":
                await pool.execute("UPDATE operation_queue SET requires_approval=TRUE WHERE id=$1", op_id)
            elif decision == "future":
                await pool.execute("UPDATE operation_queue SET scheduled_for=now()+interval '10 minutes' WHERE id=$1", op_id)
            elif decision == "restart":
                stopped = await operation_bus.stop_accounts(pool, op_id, owner, [aid])
                assert stopped["ok"] and stopped["restarting"]
            elif decision == "stop_last":
                # Account intent commits before stop_accounts calls cancel.
                # Freeze that second step; DB lease admission must already refuse.
                from unittest.mock import AsyncMock
                await pool.execute(
                    "UPDATE operation_queue SET params=jsonb_build_object('account_ids',ARRAY[$2::bigint]) WHERE id=$1",
                    op_id, aid,
                )
                mock_cancel = AsyncMock(return_value=True)
                monkeypatch.setattr(operation_bus, "cancel", mock_cancel)
                stopped = await operation_bus.stop_accounts(pool, op_id, owner, [aid])
                assert stopped["ok"] and stopped["cancelled"]
                mock_cancel.assert_awaited_once()
                assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id) == "running"
            await w.release_accounts([aid])
            allowed = decision in {"continue", "legacy_continue"}
            assert await asyncio.wait_for(task, 2) == ([aid] if allowed else [])
            assert bool(await pool.fetchval(
                "SELECT in_operation FROM tg_accounts WHERE id=$1", aid,
            )) == allowed
            assert (aid in w._accounts_in_use) == allowed
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await w.release_operation_accounts(op_id)
            await w.release_accounts([aid])
            w._op_account_demand.pop(aid, None)
            w._claim_ledger.pop(op_id, None)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            w.init_op_worker_pool(previous)


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["continue", "stop_last", "pause"])
async def test_waited_shared_join_does_not_bypass_owner_intent(monkeypatch, decision):
    from unittest.mock import AsyncMock

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w, operation_bus
    owner, holder = 9718523, 9871282
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES($1,'fixture-waited-share-fence','synthetic',TRUE) RETURNING id
        """, owner)
        dispatch = await pool.fetchrow("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,started_at,claimed_by)
            VALUES($1,'fleet_health','running',jsonb_build_object('account_ids',ARRAY[$2::bigint]),now(),$3)
            RETURNING id,started_at
        """, owner, aid, w._WORKER_ID)
        op_id = dispatch["id"]
        previous = w._db_pool
        w.init_op_worker_pool(pool)
        attempt = w._current_dispatch_attempt.set((op_id, owner, w._WORKER_ID, dispatch["started_at"]))
        try:
            assert await w._claim_shared(holder, [aid]) == [aid]
            assert w._op_shares[aid] == 1
            if decision == "stop_last":
                monkeypatch.setattr(operation_bus, "cancel", AsyncMock(return_value=True))
                assert (await operation_bus.stop_accounts(pool, op_id, owner, [aid]))["cancelled"]
            elif decision == "pause":
                await pool.execute("UPDATE operation_queue SET pause_requested=TRUE WHERE id=$1", op_id)
            got = await w._claim_with_provisional(
                pool, [aid], op_id=op_id, shared=True, after_background_wait=True,
            )
            allowed = decision == "continue"
            assert got == ([aid] if allowed else [])
            assert w._op_shares[aid] == (2 if allowed else 1)
            assert (aid in w._operation_account_locks.get(op_id, set())) == allowed
            assert await pool.fetchval("SELECT op_lease_owner FROM tg_accounts WHERE id=$1", aid) == w._WORKER_ID
        finally:
            w._current_dispatch_attempt.reset(attempt)
            await w.release_operation_accounts(op_id)
            await w.release_operation_accounts(holder)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            w.init_op_worker_pool(previous)

@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [
    "confirmed", "paused", "unknown", "timeout", "cancelled", "mixed", "rebound", "rebound_in_query",
])
async def test_direct_wait_does_not_mistake_release_in_flight_for_busy(monkeypatch, outcome):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: False)
    monkeypatch.setattr(w, "_BG_HOLD_POLL_S", 0.01)
    monkeypatch.setattr(w, "_BG_HOLD_WAIT_S", 2.0)
    owner = 9718516
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES($1,'fixture-confirm-background-release','synthetic',TRUE) RETURNING id
        """, owner)
        row = await pool.fetchrow("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,started_at,claimed_by)
            VALUES($1,'fleet_health','running','{}',now(),$2) RETURNING id,started_at
        """, owner, w._WORKER_ID)
        op_id = row["id"]
        spare = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES($1,'fixture-release-spare','synthetic',TRUE) RETURNING id
        """, owner) if outcome == "mixed" else None
        previous = w._db_pool
        w.init_op_worker_pool(pool)
        release_entered, release_commit, first_poll = (asyncio.Event() for _ in range(3))
        real_release, real_note, real_claim = w._db_release, w._note_op_demand, w._db_claim
        take = releasing = None

        def capture_demand(ids):
            real_note(ids)
            first_poll.set()

        async def delayed_release(ids):
            release_entered.set()
            await release_commit.wait()
            if outcome == "unknown":
                return False
            return await real_release(ids)

        async def switch_pool_during_claim(ids, **kwargs):
            result = await real_claim(ids, **kwargs)
            if outcome == "rebound_in_query" and kwargs.get("confirmation_pool") is not pool:
                assert result == [aid]
                w.init_op_worker_pool(None)
                w.init_op_worker_pool(pool)
            return result

        async def claim():
            op = w._current_op.set(op_id)
            attempt = w._current_dispatch_attempt.set((op_id, owner, w._WORKER_ID, row["started_at"]))
            try:
                if spare is not None:
                    return await w.claim_background_held([aid, spare])
                return await w.try_claim_accounts([aid], bg_wait_s=0.5 if outcome == "timeout" else None)
            finally:
                w._current_dispatch_attempt.reset(attempt)
                w._current_op.reset(op)

        try:
            assert await w.try_claim_account(aid)
            with monkeypatch.context() as m:
                m.setattr(w, "_db_release", delayed_release)
                m.setattr(w, "_note_op_demand", capture_demand)
                m.setattr(w, "_db_claim", switch_pool_during_claim)
                releasing = asyncio.create_task(w.release_accounts([aid]))
                await asyncio.wait_for(release_entered.wait(), 1)
                take = asyncio.create_task(claim())
                if spare is not None:
                    assert await asyncio.wait_for(asyncio.shield(take), 0.3) == [spare]
                    assert not releasing.done()
                    assert await pool.fetchval("SELECT in_operation FROM tg_accounts WHERE id=$1", spare)
                    await real_release([spare])
                    return
                await asyncio.wait_for(first_poll.wait(), 1)
                done, _ = await asyncio.wait({take}, timeout=0.1)
                assert not done, f"attempt ended before release acknowledgement: {take.result()}"
                assert await pool.fetchval("SELECT in_operation FROM tg_accounts WHERE id=$1", aid)
                if outcome == "paused":
                    await pool.execute("UPDATE operation_queue SET pause_requested=TRUE WHERE id=$1", op_id)
                if outcome == "timeout":
                    assert await asyncio.wait_for(take, 1) == []
                    assert not releasing.done()
                elif outcome == "cancelled":
                    take.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await take
                    assert not releasing.done()
                if outcome == "rebound":
                    w.init_op_worker_pool(None)
                    w.init_op_worker_pool(pool)
                release_commit.set()
                await releasing
                if outcome != "cancelled":
                    assert await asyncio.wait_for(take, 1) == ([aid] if outcome == "confirmed" else [])
                if outcome == "rebound_in_query":
                    # A rebind after the SQL update but before transaction exit
                    # rolls the reservation back; the normal reaper retires the ticket.
                    await w._reap_daily_provisionals(pool)
                assert not w._background_release_receipts.get(aid)
                assert bool(await pool.fetchval(
                    "SELECT in_operation FROM tg_accounts WHERE id=$1", aid,
                )) == (outcome in {"confirmed", "unknown"})
                assert (aid in w._accounts_in_use) == (outcome == "confirmed")
        finally:
            release_commit.set()
            await asyncio.gather(*(task for task in (take, releasing) if task is not None),
                                 return_exceptions=True)
            await w.release_accounts([aid] if spare is None else [aid, spare])
            w._drop_op_demand([aid] if spare is None else [aid, spare])
            w._daily_uncertain_releases.discard(aid)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])",
                               [aid] if spare is None else [aid, spare])
            w.init_op_worker_pool(previous)
