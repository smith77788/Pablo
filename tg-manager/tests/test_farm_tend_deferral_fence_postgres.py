"""A parked Farm attempt must not rewrite another attempt's due slot."""
import asyncio
import inspect
import os
from datetime import timedelta
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest

_DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not _DSN, reason="requires disposable PostgreSQL")
_CHANGES = [
    "current", "cancelled", "paused", "approval", "rescheduled", "worker", "new_attempt",
    "queue_owner", "resource_owner", "new_slot", "new_backup", "creator_changed",
    "resource_ended", "resource_rebound", "resource_kind_changed", "queue_locked", "missing_claim",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", _CHANGES)
async def test_farm_local_defer_requires_current_attempt_and_slot(monkeypatch, change):
    from services import account_manager, op_worker as worker, resource_farm_ops as farm

    assert urlsplit(_DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    owner, creator = 95609013 + 10 * _CHANGES.index(change), 12
    async with asyncpg.create_pool(_DSN, min_size=2, max_size=4) as pool:
        res = await pool.fetchrow(
            "INSERT INTO farm_resources(owner_id,kind,status,creator_acc_id,tg_id,next_post_at) "
            "VALUES($1,'channel','warming',$2,101,now()-interval '1 minute') RETURNING id,next_post_at,last_error",
            owner, creator,
        )
        job = await pool.fetchrow(
            "INSERT INTO operation_queue(owner_id,op_type,status,started_at,claimed_by,params) "
            "VALUES($1,'farm_tend','running',now(),$2,'{}') RETURNING id,started_at",
            owner, worker._WORKER_ID,
        )
        try:
            original_due = res["next_post_at"]
            expected = original_due
            connection = txn = None
            owner_changes = {
                "cancelled": "status='cancelled'",
                "paused": "pause_requested=true",
                "approval": "requires_approval=true",
                "rescheduled": "scheduled_for=now()+interval '1 day'",
                "worker": "claimed_by='different-fixture-worker'",
                "new_attempt": "started_at=started_at+interval '1 second'",
                "queue_owner": "owner_id=owner_id+1",
            }
            resource_changes = {
                "resource_owner": "owner_id=owner_id+1",
                "new_slot": "next_post_at=next_post_at+interval '10 minutes'",
                "new_backup": "backup_acc_id=51",
                "creator_changed": "creator_acc_id=creator_acc_id+1",
                "resource_ended": "status='transferred'",
                "resource_rebound": "tg_id=102",
                "resource_kind_changed": "kind='group'",
            }

            async def observed_selector(_pool, selected_owner, ids, action):
                nonlocal expected, connection, txn
                assert (selected_owner,ids,action) == (owner,[creator],"post")
                if change in owner_changes:
                    await pool.execute(
                        "UPDATE operation_queue SET "+owner_changes[change]+" WHERE id=$1", job["id"])
                if change in resource_changes:
                    expected = await pool.fetchval(
                        "UPDATE farm_resources SET "+resource_changes[change]+
                        " WHERE id=$1 RETURNING next_post_at", res["id"])
                if change == "queue_locked":
                    connection = await pool.acquire()
                    txn = connection.transaction()
                    await txn.start()
                    await connection.fetchval("SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", job["id"])
                return []

            def forbidden(*args, **kwargs):
                pytest.fail("local guard should not dispatch an external action")

            monkeypatch.setattr(farm, "_accounts", observed_selector)
            monkeypatch.setattr(farm, "_maintain", AsyncMock())
            monkeypatch.setattr(account_manager, "post_to_channel", forbidden)
            monkeypatch.setattr(farm.tg, "bot_alive", forbidden)
            kwargs = {}
            if "claimed_at" in inspect.signature(worker._dispatch_farm_tend).parameters and change != "missing_claim":
                kwargs["claimed_at"] = job["started_at"]
            try:
                # Same dispatcher before/after. This is synthetic durable state, no live worker or credentials.
                result = await asyncio.wait_for(
                    worker._dispatch_farm_tend(pool, None, job["id"], owner, {}, **kwargs), timeout=2,
                )
            finally:
                if txn is not None:
                    await txn.rollback()
                    await pool.release(connection)
            state = await pool.fetchrow(
                "SELECT next_post_at,last_error FROM farm_resources WHERE id=$1", res["id"])
            if change == "current":
                assert state["next_post_at"] > original_due + timedelta(hours=1)
                assert state["last_error"] is not None
            else:
                assert state["next_post_at"] == expected
                assert state["last_error"] is None
            assert result["ok"] == 0
            assert await pool.fetchval("SELECT count(*) FROM farm_post_log WHERE resource_id=$1", res["id"]) == 0
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", job["id"])
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", res["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("built_in", [True, False], ids=["farm-adapter", "dynamic-handler"])
async def test_worker_passes_private_attempt_only_to_the_farm_adapter(monkeypatch, built_in):
    from datetime import datetime, timezone
    from services import account_manager, flood_engine, op_worker as worker

    op_id, owner = 552, 554
    claim = datetime(2026, 12, 10, tzinfo=timezone.utc)
    pool, bot, called = object(), object(), []

    async def handler(*args, **kwargs):
        called.append((args, kwargs))
        raise worker._ProjectAttemptStopped

    for name, stub in {
        "_active_lock": asyncio.Lock(),
        "_active_op_ids": {op_id},
        "_get_owner_semaphore": AsyncMock(return_value=asyncio.Semaphore(1)),
        "circuit_breaker_status": AsyncMock(return_value={}),
        "_admit_claimed_dispatch": AsyncMock(return_value=True),
        "_notify_operation_accepted": AsyncMock(),
        "_QUIET_PROGRESS_OPS": {"farm_tend"},
        "_safe_fetch": AsyncMock(return_value=[]),
        "release_operation_accounts": AsyncMock(),
        "handler_for": lambda _: handler,
    }.items():
        monkeypatch.setattr(worker,name,stub)
    if built_in:
        monkeypatch.setattr(worker, "_dispatch_farm_tend", handler)
    monkeypatch.setattr(worker.db, "get_proxy_policy", AsyncMock(return_value="strict"))
    monkeypatch.setattr(worker.db, "get_ipv6_subnet_or_raise", AsyncMock(return_value=None))
    monkeypatch.setattr(account_manager, "set_owner_proxy_policy", lambda *_: None)
    monkeypatch.setattr(account_manager, "set_owner_ipv6_subnet", lambda *_: None)
    monkeypatch.setattr(account_manager, "prime_account_transport", AsyncMock())
    monkeypatch.setattr(flood_engine, "hydrate_states", AsyncMock())
    await worker._run_op_task(pool, bot, {
        "id":op_id, "owner_id":owner,"op_type":"farm_tend",
        "params":{},"dispatch_claimed_at":claim,
    })
    assert called == [((pool,bot,op_id,owner,{}), {"claimed_at": claim} if built_in else {})]
    worker.release_operation_accounts.assert_awaited_once_with(op_id)
