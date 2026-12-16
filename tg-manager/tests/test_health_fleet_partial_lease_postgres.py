"""A whole-fleet health check must not report completion of an unclaimed account."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["whole_partial", "explicit_partial", "whole_complete", "whole_waits"])
async def test_queue_health_receipt_preserves_unclaimed_owned_candidates(monkeypatch, mode):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from database import db
    from services import account_health, account_manager, op_worker as worker

    async def noop(*args, **kwargs):
        return None

    def forbidden(*args, **kwargs):
        pytest.fail("Test must never open a Telegram transport")

    monkeypatch.setattr(worker, "_active_op_ids", set())
    monkeypatch.setattr(worker, "_active_op_tasks", set())
    monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
    monkeypatch.setattr(worker, "_op_started_mono", {})
    monkeypatch.setattr(worker, "_shutting_down", False)
    monkeypatch.setattr(worker, "_notify_operation_accepted", noop)
    monkeypatch.setattr(db, "notify_if_enabled", noop)
    monkeypatch.setattr(account_health, "load_from_db", noop)
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    owner = 84664001
    calls = []

    async def fake_probe(session, *, _acc, check_spambot):
        assert session == "fixture-session" and check_spambot is False
        calls.append(_acc["id"])
        return {"status": "active", "reason": "fixture confirmed", "restriction_checked": True}

    monkeypatch.setattr(account_manager, "check_account_status_full", fake_probe)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        worker.init_op_worker_pool(pool)
        ids, op = [], None
        try:
            for pos, uid in enumerate([owner, owner, owner + 1]):
                ids.append(await pool.fetchval("""
                    INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
                    VALUES($1,$2,'fixture-session',TRUE,'fixture_unchanged') RETURNING id
                """, uid, f"fixture-fleet-partial:{pos}"))
            available, other, foreign = ids
            if mode != "whole_complete":
                await pool.execute("""
                    UPDATE tg_accounts SET op_lease_owner='synthetic-other-worker',
                           op_lease_until=NOW()+interval '5 minutes' WHERE id=ANY($1::int[])
                """, [available, other] if mode == "whole_waits" else [other])
            params = {"check_spambot": False}
            if mode == "explicit_partial":
                params["account_ids"] = [available, other]
            # Seed an exact live claim for this fixture, then execute the real
            # task and closure. Polling a shared test queue could dispatch an
            # unrelated fixture left by another shard/test.
            claimed = await pool.fetchrow("""
                INSERT INTO operation_queue(
                  owner_id,op_type,status,params,total_items,done_items,label,claimed_by,started_at)
                VALUES($1,'check_accounts_health','running',$2::jsonb,2,0,
                       'Synthetic fleet receipt',$3,clock_timestamp())
                RETURNING *, started_at AS dispatch_claimed_at
            """, owner, json.dumps(params), worker._WORKER_ID)
            op = claimed["id"]
            await asyncio.wait_for(worker._run_op_task(pool, None, dict(claimed)), 10)
            receipt = await pool.fetchrow(
                "SELECT status,total_items,done_items,result FROM operation_queue WHERE id=$1", op)
            if mode == "whole_waits":
                assert tuple(receipt) == ("pending", 2, 0, None)
                assert calls == []
                assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", op) == 0
                assert await pool.fetchval("""
                    SELECT count(*) FROM tg_accounts
                    WHERE id=ANY($1::int[]) AND op_lease_owner='synthetic-other-worker'
                      AND op_lease_until > now() AND acc_status='fixture_unchanged'
                """, [available, other]) == 2
                return
            result = json.loads(receipt["result"])
            complete = mode == "whole_complete"
            assert tuple(receipt)[:3] == (("done", 2, 2) if complete else ("partial", 1, 1))
            assert result["checked"] == (2 if complete else 1)
            assert result["candidate_accounts"] == 2
            assert result["not_claimed"] == (0 if complete else 1)
            assert sorted(calls) == ([available, other] if complete else [available])
            assert await pool.fetchval("SELECT acc_status FROM tg_accounts WHERE id=$1", foreign) == "fixture_unchanged"
            if not complete:
                assert "Не допущены к проверке: 1 из 2" in result["summary"]
                untouched = await pool.fetchrow("""
                    SELECT acc_status,op_lease_owner,op_lease_until > now() FROM tg_accounts WHERE id=$1
                """, other)
                assert tuple(untouched) == ("fixture_unchanged", "synthetic-other-worker", True)
                assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1", op) == 1
        finally:
            if op is not None:
                await pool.execute("DELETE FROM operation_queue WHERE id=$1", op)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", ids)
            worker.init_op_worker_pool(None)
