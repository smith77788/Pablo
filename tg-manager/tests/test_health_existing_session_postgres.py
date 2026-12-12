"""Fault-inject the same stored session while running a defensive health check."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
async def test_failed_client_construction_does_not_leave_a_busy_session(monkeypatch):
    from services import account_manager as am

    account, stored = {"id": 9718485}, "synthetic-construction-failure"
    key = am._session_key(stored, account)

    def broken(*args, **kwargs):
        raise ValueError("synthetic construction failure before any connect")

    monkeypatch.setattr(am, "_make_client", broken)
    try:
        try:
            await am.check_account_status_full(stored, account, check_spambot=False)
        except ValueError:
            pass
        assert am._try_acquire_session(key), "constructor left a phantom session owner"
    finally:
        am._release_session(key)


@pytest.mark.asyncio
async def test_queue_records_busy_session_as_unchecked_without_reactivating(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from database import db
    from services import account_health, account_manager as am, op_worker as worker

    async def nothing(*args, **kwargs):
        return None

    def forbidden(*args, **kwargs):
        pytest.fail("busy session must not construct a second Telegram client")

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(db, "notify_if_enabled", nothing)
    monkeypatch.setattr(worker, "_notify_operation_accepted", nothing)
    monkeypatch.setattr(account_health, "load_from_db", nothing)
    monkeypatch.setattr(am, "_make_client", forbidden)

    owner, stored = 9718486, "synthetic-existing-health-transport"
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")
        await pool.execute("INSERT INTO platform_users(user_id,settings_json) VALUES($1,'{}')", owner)
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,status_reason) "
            "VALUES($1,'fixture-existing-transport',$2,FALSE,'no_session','previous observation') RETURNING id",
            owner, stored,
        )
        before = await pool.fetchrow(
            "SELECT is_active,acc_status,status_reason,status_checked_at,health_state_revision "
            "FROM tg_accounts WHERE id=$1", aid,
        )
        oid = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items) "
            "VALUES($1,'check_accounts_health','pending',$2::jsonb,1,0) RETURNING id",
            owner, json.dumps({"account_ids": [aid], "check_spambot": False}),
        )
        key = am._session_key(stored, {"id": aid})
        assert am._try_acquire_session(key)
        worker.init_op_worker_pool(pool)
        # Сброс аренды/окна replica_guard: фоновые циклы прошлых тестов
        # иначе дают acquire=False и «pool is closing» на claim.
        from services import replica_guard as _rguard
        monkeypatch.setattr(_rguard, "_lease_held_by", None)
        monkeypatch.setattr(_rguard, "_local_lease_windows", {})
        # Хвостовые задачи прошлых тестов держат claim на уже мёртвом пуле
        # («pool is closing») и снимают op_id из реестра до нашего _process_pending.
        for _t in list(worker._active_op_tasks):
            _t.cancel()
        worker._active_op_ids.clear()
        worker._active_op_tasks.clear()
        # Хвостовые pending/running других тестов шардa; СВОЙ op уже вставлен.
        await pool.execute(
            "DELETE FROM operation_queue WHERE status IN ('pending','running') AND id != $1",
            oid)

        task = None
        try:
            await worker._process_pending(pool, None, slot_cap=1)
            task, = [t for t in worker._active_op_tasks if t.get_name() == f"op:{oid}"]
            await asyncio.wait_for(asyncio.shield(task), 5)
            observed = await pool.fetchrow(
                "SELECT is_active,acc_status,status_reason,status_checked_at,health_state_revision "
                "FROM tg_accounts WHERE id=$1", aid,
            )
            assert observed == before
            row = await pool.fetchrow("SELECT status,done_items,result FROM operation_queue WHERE id=$1", oid)
            receipt = json.loads(row["result"])
            assert row["status"] == "partial" and row["done_items"] == 1
            assert receipt["checked"] == 0 and receipt["status_counts"] == {"session_busy": 1}
            assert receipt["reactivated"] == 0 and receipt["unchanged"] == 1
            entry = await pool.fetchrow("SELECT status,message FROM operation_log WHERE op_id=$1", oid)
            assert entry["status"] == "skipped" and "проверка не выполнена" in entry["message"]
            assert not am._try_acquire_session(key), "health check released someone else's session"
        finally:
            am._release_session(key)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", oid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            await pool.execute("DELETE FROM platform_users WHERE user_id=$1", owner)
            worker.init_op_worker_pool(None)
