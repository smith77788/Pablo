"""A late fleet wait must only update the exact builtin health attempt."""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest


@asynccontextmanager
async def _isolated_migrated(monkeypatch):
    from database import db
    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    if not dsn:
        pytest.skip("requires isolated loopback PostgreSQL")
    uri = urlsplit(dsn)
    host, port = uri.hostname, uri.port
    label = f"[{host}]" if host == "::1" else host
    authority = label if port is None else f"{label}:{port}"
    if (uri.scheme not in {"postgres", "postgresql"}
            or host not in {"127.0.0.1", "::1", "localhost"}
            or uri.netloc.rsplit("@", 1)[-1] != authority or uri.query or uri.fragment):
        raise ValueError("a single disposable loopback PostgreSQL DSN is required")
    name = "test_migration_health_wait_" + uuid4().hex
    isolated = urlunsplit((uri.scheme, uri.netloc, "/" + name, "", ""))
    admin = await asyncpg.connect(dsn)
    created = False
    try:
        await admin.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        created = True
        with monkeypatch.context() as env:
            env.setattr(db, "DATABASE_URL", isolated)
            pool = await db.create_pool()
        try:
            assert await pool.fetchval("SELECT current_database()") == name
            yield isolated, pool
        finally:
            await pool.close()
    finally:
        try:
            if created:
                await admin.execute(f"DROP DATABASE {name}")
        finally:
            await admin.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("expired,change", [
    (False, "current"), (True, "current"),
    (False, "other_worker"), (True, "same_worker_next_attempt"),
    (False, "other_owner"), (True, "reset_wait_clock"),
    (False, "pause"), (True, "pause"),
    (False, "approval"), (True, "approval"),
    (False, "schedule"), (True, "schedule"),
    (False, "cancelled"), (True, "cancelled"),
    (True, "late_pause"), (True, "late_approval"), (True, "late_schedule"),
    (False, "type_changed"), (False, "unreadable_wait"), (True, "unreadable_result"),
    (False, "receipt"), (False, "receipt_and_pause"), (True, "late_receipt_and_pause"),
    (False, "existing_receipt"), (False, "empty_object_receipt"),
])
async def test_late_health_fleet_wait_respects_attempt_and_owner_intent(monkeypatch, expired, change):
    from database import db
    from services import account_manager, flood_engine, health_transport_settings, op_worker as worker

    owner = 9740331
    recorded = []
    changed_field = change.removeprefix("late_")
    changes = {
        "other_worker": "claimed_by='synthetic-successor',started_at=clock_timestamp()",
        "same_worker_next_attempt": "started_at=clock_timestamp()",
        "other_owner": "owner_id=9740332",
        "reset_wait_clock": "acct_wait_since=clock_timestamp()",
        "pause": "pause_requested=TRUE",
        "approval": "requires_approval=TRUE",
        "schedule": "scheduled_for=clock_timestamp()+interval '1 hour'",
        "cancelled": "status='cancelled',finished_at=clock_timestamp()",
        "type_changed": "op_type='contacts_sync'",
        "receipt": """result='{"existing":true}'::jsonb""",
        "empty_object_receipt": "result='{}'::jsonb",
        "receipt_and_pause": """result='{"existing":true}'::jsonb,pause_requested=TRUE""",
    }

    def forbidden(*_a, **_kw):
        pytest.fail("the owner check has no available account; transport must never open")

    async def announce(_pool, op_id, owner_id, op_type, _params, status, ok, failed, *_a, **_kw):
        recorded.append((op_id, owner_id, op_type, status, ok, failed))

    for name in ("circuit_breaker_status", "_notify_operation_accepted", "_notify_owner_about_op"):
        monkeypatch.setattr(worker, name, AsyncMock(return_value={}))
    monkeypatch.setattr(worker, "_announce_op_outcome", announce)
    monkeypatch.setattr(worker, "_claim_available_accounts", AsyncMock(return_value=[]))
    monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
    monkeypatch.setattr(worker, "_active_op_ids", set())
    monkeypatch.setattr(worker, "_active_op_tasks", set())
    monkeypatch.setattr(worker, "_owner_semaphores", {})
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setattr(account_manager, "check_account_status_full", forbidden)
    monkeypatch.setattr(health_transport_settings, "prime", AsyncMock())
    monkeypatch.setattr(flood_engine, "hydrate_states", AsyncMock())
    monkeypatch.setattr(db, "notify_if_enabled", AsyncMock())

    async with _isolated_migrated(monkeypatch) as (dsn, pool):
        async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as peer:
            account_id = await pool.fetchval(
                """INSERT INTO tg_accounts (owner_id,phone,session_str,is_active)
                   VALUES ($1,'fixture-health-wait','synthetic',TRUE) RETURNING id""", owner)
            row = await pool.fetchrow(
                """INSERT INTO operation_queue(owner_id,op_type,params,status,claimed_by,started_at,
                                                  acct_wait_since,total_items,done_items,last_error)
                   VALUES($1,'check_accounts_health',$2::jsonb,'running',$3,NOW()-interval '1 second',
                          CASE WHEN $4 THEN NOW()-interval '2 days' ELSE NOW() END,3,0,'prior')
                   RETURNING *, started_at AS dispatch_claimed_at""",
                owner, json.dumps({"account_ids": [account_id], "check_spambot": False}),
                worker._WORKER_ID, expired)
            op_id = row["id"]
            concurrent = None
            original_read = worker._safe_fetchrow
            if change == "existing_receipt":
                async def busy_after_receipt(*args, **kwargs):
                    nonlocal concurrent
                    concurrent = await peer.fetchrow(
                        "UPDATE operation_queue SET " + changes["receipt"] + " WHERE id=$1 RETURNING *", op_id
                    )
                    return []

                worker._claim_available_accounts.side_effect = busy_after_receipt
            if change == "unreadable_result":
                ordinary_count = worker._journal_counters

                async def journal_unreadable(*args, **kwargs):
                    if kwargs.get("recovery_owner_id") is not None:
                        raise OSError("synthetic journal unavailable")
                    return await ordinary_count(*args, **kwargs)

                monkeypatch.setattr(worker, "_journal_counters", journal_unreadable)

            async def change_after_worker_read(p, sql, *args, **kwargs):
                nonlocal concurrent
                result = await original_read(p, sql, *args, **kwargs)
                at_finish = change.startswith("late_") or change in {"same_worker_next_attempt", "reset_wait_clock"}
                is_boundary = ("SELECT op_type, params, done_items, total_items, last_error" in sql
                               if at_finish else "SELECT acct_wait_since" in sql)
                if changed_field in changes and concurrent is None and result and is_boundary:
                    concurrent = await peer.fetchrow(
                        f"UPDATE operation_queue SET {changes[changed_field]} WHERE id=$1 RETURNING *", op_id)
                if change == "unreadable_wait" and is_boundary:
                    return None
                return result

            monkeypatch.setattr(worker, "_safe_fetchrow", change_after_worker_read)
            before = dict(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))
            await worker._run_op_task(pool, None, dict(row))
            after = dict(await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", op_id))
            assert worker._claim_available_accounts.await_count == 1
            if change == "current" and expired:
                assert after["status"] == "failed" and after["finished_at"]
                assert after["acct_wait_since"] is None
                assert json.loads(after["result"])["status"] == "failed"
                assert recorded == [(op_id, owner, "check_accounts_health", "failed", 0, 0)]
            elif change == "current":
                assert after["status"] == "pending" and after["scheduled_for"] >= before["acct_wait_since"]
                assert after["started_at"] is after["claimed_by"] is None
                assert after["acct_wait_since"] == before["acct_wait_since"]
                assert after["result"] is None and not recorded
            elif change in {"unreadable_wait", "unreadable_result"}:
                assert after == before and not recorded
            else:
                assert concurrent is not None
                if changed_field in {"pause", "approval", "schedule"}:
                    expected = {"pause": "paused", "approval": "waiting_approval", "schedule": "pending"}[changed_field]
                    assert after["status"] == expected
                    assert after["scheduled_for"] == concurrent["scheduled_for"]
                    assert after["started_at"] is after["claimed_by"] is after["acct_wait_since"] is None
                    assert after["last_error"] == "prior" and after["result"] is None
                else:
                    assert after == dict(concurrent), "old health attempt mutated the replacement state"
                assert not recorded


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [False, True])
async def test_only_a_committed_health_partial_reaches_its_owner(monkeypatch, replaced):
    from database import db
    from services import account_manager, flood_engine, health_transport_settings, op_worker as worker

    owner = 9740541
    reason = "Не удалось подтвердить условия проверки аккаунтов"
    notify = AsyncMock()
    announced = AsyncMock()
    transport = AsyncMock(side_effect=AssertionError("health transport must not open"))
    monkeypatch.setattr(db, "notify_if_enabled", notify)
    monkeypatch.setattr(worker, "_announce_op_outcome", announced)
    monkeypatch.setattr(account_manager, "check_account_status_full", transport)
    monkeypatch.setattr(worker, "circuit_breaker_status", AsyncMock(return_value={}))
    monkeypatch.setattr(worker, "_notify_operation_accepted", AsyncMock())
    monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
    monkeypatch.setattr(worker, "_active_op_ids", set())
    monkeypatch.setattr(worker, "_active_op_tasks", set())
    monkeypatch.setattr(worker, "_owner_semaphores", {})
    monkeypatch.setattr(health_transport_settings, "prime", AsyncMock())
    monkeypatch.setattr(flood_engine, "hydrate_states", AsyncMock())

    async def keep_selected(_op_id, accounts, _owner_id):
        return accounts

    monkeypatch.setattr(worker, "_claim_available_accounts", keep_selected)

    async with _isolated_migrated(monkeypatch) as (_, pool):
        account_id = await pool.fetchval(
            """INSERT INTO tg_accounts (owner_id,phone,session_str,is_active)
               VALUES ($1,'fixture-partial-receipt','synthetic',TRUE) RETURNING id""", owner)
        row = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,params,status,claimed_by,started_at)
               VALUES($1,'check_accounts_health',$2::jsonb,'running',$3,NOW()-interval '1 second')
               RETURNING *, started_at AS dispatch_claimed_at""",
            owner, json.dumps({"account_ids": [account_id], "check_spambot": False}),
            worker._WORKER_ID,
        )
        oid = row["id"]
        blocked = 0

        class AdmissionFault:
            def __getattr__(self, attr):
                return getattr(pool, attr)

            async def fetchrow(self, query, *args, **kwargs):
                nonlocal blocked
                if query == worker._HEALTH_PROBE_ADMISSION:
                    blocked += 1
                    if replaced:
                        await pool.execute(
                            "UPDATE operation_queue SET claimed_by='fixture-successor',"
                            "started_at=clock_timestamp() WHERE id=$1", oid)
                    raise TimeoutError("synthetic admission check")
                return await pool.fetchrow(query, *args, **kwargs)

        await worker._run_op_task(AdmissionFault(), None, dict(row))
        after = await pool.fetchrow(
            "SELECT status, result, error_msg, claimed_by FROM operation_queue WHERE id=$1", oid)
        assert blocked == 1
        transport.assert_not_awaited()
        if replaced:
            assert after["status"] == "running" and after["claimed_by"] == "fixture-successor"
            assert after["result"] is None
            announced.assert_not_awaited()
            notify.assert_not_awaited()
        else:
            assert after["status"] == "partial" and after["error_msg"] == reason
            receipt = json.loads(after["result"])
            assert receipt["status"] == "partial" and receipt.get("summary") == reason
            assert not receipt.get("ok") and not receipt.get("failed")
            announced.assert_awaited_once()
            assert announced.await_args.args[1:6] == (oid, owner, "check_accounts_health", json.loads(row["params"]), "partial")
            assert announced.await_args.args[8] == reason
            notify.assert_awaited_once()
            assert notify.await_args.args[2:4] == (owner, "op_complete")
            assert reason in notify.await_args.args[4]
            assert notify.await_args.kwargs["dedup_key"] == f"done:{oid}"
