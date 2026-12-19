"""A quick owned health check must not mistake local release for durable release."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", (False, True))
@pytest.mark.parametrize("scenario", ("confirmed", "cancelled", "paused", "unknown",
                                      "remote", "zero_match", "timeout", "replacement_pool",
                                      "pool_round_trip", "changed_scope", "extra_params", "legacy", "key_share",
                                      "late_claim_ack"))
async def test_quick_health_handoff_requires_current_confirmed_release(monkeypatch, shared, scenario):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import op_worker as w, operation_bus
    owner = 9718519
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: shared)
    monkeypatch.setattr(w, "_BG_HOLD_WAIT_S", 0.40 if scenario in {"timeout", "late_claim_ack"} else 2.0)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        previous = w._db_pool
        w.init_op_worker_pool(pool)
        await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)
        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES($1,'fixture-quick-owned-handoff','synthetic',TRUE) RETURNING id
        """, owner)
        aux = None
        if scenario == "legacy":
            aux = await pool.fetchval("""
                INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
                VALUES($1,'fixture-ordinary-release','synthetic',TRUE) RETURNING id
            """, owner)
        assert aid not in w._daily_uncertain_releases
        row = await pool.fetchrow("""
            INSERT INTO operation_queue(owner_id,op_type,status,params,started_at,claimed_by)
            VALUES($1,'check_accounts_health','running',$2::jsonb,now(),$3) RETURNING id,started_at
        """, owner, json.dumps({"account_ids": [aid], "check_spambot": False}), w._WORKER_ID)
        op_id = row["id"]
        entered, clear, demand = asyncio.Event(), asyncio.Event(), asyncio.Event()
        claim_entered, claim_clear = asyncio.Event(), asyncio.Event()
        db_claim = w._db_claim
        db_release, note = w._db_release_witnessed_background, w._note_op_demand
        active = None
        task = None

        def note_demand(ids):
            note(ids)
            demand.set()

        async def held_release(releasing_pool, ids):
            if aid not in ids:
                return await db_release(releasing_pool, ids)
            assert releasing_pool is pool
            entered.set()
            await clear.wait()
            if scenario == "zero_match":
                await pool.execute("""
                    UPDATE tg_accounts SET op_lease_owner='synthetic-other-replica'
                    WHERE id=$1
                """, aid)
            confirmed_ids = await db_release(releasing_pool, ids)
            if scenario == "remote":
                assert aid in confirmed_ids
                await pool.execute("""
                    UPDATE tg_accounts SET in_operation=TRUE, op_lease_owner='synthetic-other-replica',
                        op_lease_until=now()+interval '1 minute' WHERE id=$1
                """, aid)
            if scenario == "zero_match":
                assert aid not in confirmed_ids
                # An independent release must not get credited to our UPDATE.
                await pool.execute("""
                    UPDATE tg_accounts SET in_operation=FALSE, op_lease_owner=NULL,
                        op_lease_until=NULL WHERE id=$1
                """, aid)
            return None if scenario == "unknown" else confirmed_ids

        async def held_claim(ids, **kwargs):
            result = await db_claim(ids, **kwargs)
            if scenario == "late_claim_ack" and aid in ids:
                assert result == [aid]
                claim_entered.set()
                await claim_clear.wait()
            return result

        async def claim():
            token = w._current_op.set(op_id)
            attempt = w._current_dispatch_attempt.set((op_id, owner, w._WORKER_ID, row["started_at"]))
            handoff = w._quick_health_handoff.set(True)
            try:
                rows = await w._claim_available_accounts(op_id, [{"id": aid}], owner)
                return [r["id"] for r in rows]
            finally:
                w._quick_health_handoff.reset(handoff)
                w._current_dispatch_attempt.reset(attempt)
                w._current_op.reset(token)

        try:
            assert await w.try_claim_account(aid)
            if aux is not None:
                assert await w.try_claim_account(aux)
                await pool.execute("UPDATE tg_accounts SET op_lease_owner=NULL WHERE id=$1", aid)
            monkeypatch.setattr(w, "_db_release_witnessed_background", held_release)
            if scenario == "late_claim_ack":
                monkeypatch.setattr(w, "_db_claim", held_claim)
            monkeypatch.setattr(w, "_note_op_demand", note_demand)
            task = asyncio.create_task(claim())
            await asyncio.wait_for(demand.wait(), 1)
            active = asyncio.create_task(w.release_accounts([aid] if aux is None else [aid, aux]))
            await asyncio.wait_for(entered.wait(), 1)
            assert w._daily_releases_in_flight.get(aid) == 1
            assert await pool.fetchval("SELECT in_operation FROM tg_accounts WHERE id=$1", aid)
            assert not (await asyncio.wait({task}, timeout=0.08))[0]
            if scenario == "cancelled":
                assert await operation_bus.cancel(pool, op_id, owner)
            elif scenario == "paused":
                await pool.execute("UPDATE operation_queue SET pause_requested=TRUE WHERE id=$1", op_id)
            elif scenario == "changed_scope":
                await pool.execute(
                    "UPDATE operation_queue SET params=jsonb_set(params, '{cross_owner}', 'true') WHERE id=$1",
                    op_id,
                )
            elif scenario == "extra_params":
                await pool.execute(
                    "UPDATE operation_queue SET params=params || $2::jsonb WHERE id=$1",
                    op_id, json.dumps({"unrecognized": True}),
                )
            elif scenario == "timeout":
                assert await asyncio.wait_for(task, 1) == []
            elif scenario in {"replacement_pool", "pool_round_trip"}:
                async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as replacement:
                    w.init_op_worker_pool(replacement)
                    if scenario == "pool_round_trip":
                        w.init_op_worker_pool(pool)
                    clear.set()
                    await asyncio.wait_for(active, 1)
                    assert await asyncio.wait_for(task, 1) == []
                    w.init_op_worker_pool(pool)
            if scenario == "late_claim_ack":
                clear.set()
                await asyncio.wait_for(active, 1)
                await asyncio.wait_for(claim_entered.wait(), 1)
                assert await asyncio.wait_for(task, 1) == []
                ticket = w._daily_provisional_leases[aid]
                assert ticket.abandoned and not ticket.task.done()
                claim_clear.set()
                assert await asyncio.wait_for(ticket.task, 1) == [aid]
                assert await pool.fetchval("SELECT in_operation FROM tg_accounts WHERE id=$1", aid)
                await w._reap_daily_provisionals(pool)
                assert w._daily_provisional_leases[aid] is ticket
                # Observe an expired synthetic reservation. Do not shorten the
                # runtime lease TTL or add a release action to the worker.
                await pool.execute(
                    "UPDATE tg_accounts SET op_lease_until=now()-interval '1 second' WHERE id=$1", aid,
                )
                await w._reap_daily_provisionals(pool)
                assert aid not in w._daily_provisional_leases
            elif scenario == "key_share":
                async with pool.acquire() as conn, conn.transaction():
                    await conn.fetchrow("SELECT id FROM tg_accounts WHERE id=$1 FOR KEY SHARE", aid)
                    clear.set()
                    await asyncio.wait_for(active, 1)
                    assert await asyncio.wait_for(task, 1) == [aid]
            else:
                clear.set()
                await asyncio.wait_for(active, 1)
                assert await asyncio.wait_for(task, 1) == ([aid] if scenario == "confirmed" else [])
            if scenario == "remote":
                assert await pool.fetchval("SELECT op_lease_owner FROM tg_accounts WHERE id=$1", aid) == "synthetic-other-replica"
            if scenario == "unknown":
                assert aid in w._daily_uncertain_releases
            if aux is not None:
                rows = await pool.fetch("""
                    SELECT in_operation, op_lease_owner, op_lease_until
                      FROM tg_accounts WHERE id=ANY($1::int[])
                """, [aid, aux])
                assert [tuple(r) for r in rows] == [(False, None, None), (False, None, None)]
            assert aid not in w._quick_health_release_waiters
            assert (aid in w._accounts_in_use) == (scenario in {"confirmed", "key_share"})
        finally:
            clear.set()
            claim_clear.set()
            await asyncio.gather(*(t for t in (task, active) if t is not None),
                                 return_exceptions=True)
            w.init_op_worker_pool(pool)
            monkeypatch.setattr(w, "_db_release_witnessed_background", db_release)
            await w.release_operation_accounts(op_id)
            w._daily_uncertain_releases.discard(aid)
            w._op_account_demand.pop(aid, None)
            w._claim_ledger.pop(op_id, None)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])",
                               [aid] if aux is None else [aid, aux])
            w.init_op_worker_pool(previous)
