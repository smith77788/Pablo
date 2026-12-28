"""Manual health checks persist only the requesting owner's fresh active cohort."""
import asyncio
import json

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["former_active", "empty", "transferred", "disabled_at_write", "admin"])
async def test_manual_check_snapshots_only_fresh_owner_accounts(monkeypatch, case, migrated_test_dsn):
    # The real worker claims the global queue head, not an ID passed by the test.
    dsn = migrated_test_dsn
    from database import db
    from services import account_health as health, account_manager, op_worker

    owner, other = 9718421, 9718422
    requester = other if case == "admin" else owner
    if case == "admin":
        monkeypatch.setenv("ADMIN_IDS", str(requester))

    async def nothing(*args, **kwargs):
        return None

    def forbidden(*args, **kwargs):
        pytest.fail("synthetic fixture must not use Telegram")

    async def probe(*args, **kwargs):
        return {"status": "active", "restriction_checked": True}

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(db, "notify_if_enabled", nothing)
    monkeypatch.setattr(op_worker, "_notify_operation_accepted", nothing)
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setattr(account_manager, "check_account_status_full", probe)
    monkeypatch.setattr(health, "_health_cache", {})
    load = health.load_from_db

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        # The Mini App adds this field in its inline startup migrations.
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")
        op_worker.init_op_worker_pool(pool)
        # Сброс аренды/окна replica_guard: фоновые циклы прошлых тестов
        # иначе дают acquire=False и «pool is closing» на claim.
        from services import replica_guard as _rguard
        monkeypatch.setattr(_rguard, "_lease_held_by", None)
        monkeypatch.setattr(_rguard, "_local_lease_windows", {})
        # Хвостовые задачи прошлых тестов держат claim на уже мёртвом пуле
        # («pool is closing») и снимают op_id из реестра до нашего _process_pending.
        for _t in list(op_worker._active_op_tasks):
            _t.cancel()
        op_worker._active_op_ids.clear()
        op_worker._active_op_tasks.clear()
        await pool.execute(
            "DELETE FROM operation_queue WHERE status IN ('pending','running')")


        async def account(tid, phone):
            return await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status) "
                "VALUES($1,$2,'synthetic-only',true,'active') RETURNING id", tid, phone)

        checked = await account(owner, "snapshot-checked")
        stale = await account(owner, "snapshot-stale")
        foreign = await account(other, "snapshot-foreign")
        peer = await account(owner, "snapshot-peer") if case == "former_active" else None
        account_ids = [checked, stale, foreign] + ([peer] if peer is not None else [])
        await load(pool, owner)
        await load(pool, other)
        await pool.execute("UPDATE tg_accounts SET is_active=false WHERE id=$1", stale)
        if case == "empty":
            async def probe(*args, **kwargs):
                return {"status": "session_expired", "auth_error": True, "reason": "fixture"}
            monkeypatch.setattr(account_manager, "check_account_status_full", probe)
        loads, snapshot_queries = [], []
        original_persist = health._persist_health_snapshots

        async def capture_load(pool, uid, **kwargs):
            loaded = await load(pool, uid, **kwargs)
            loads.append(uid)
            if case == "transferred":
                await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", checked, other)
            return loaded

        class ReadWitness:
            async def fetch(self, sql, *args):
                snapshot_queries.append(sql)
                return await pool.fetch(sql, *args)

            async def execute(self, sql, *args):
                snapshot_queries.append(sql)
                if case == "disabled_at_write":
                    await pool.execute("UPDATE tg_accounts SET is_active=false WHERE id=$1", checked)
                return await pool.execute(sql, *args)

        async def capture_persist(_pool, uid, **kwargs):
            return await original_persist(ReadWitness(), uid, **kwargs)

        monkeypatch.setattr(health, "load_from_db", capture_load)
        monkeypatch.setattr(health, "_persist_health_snapshots", capture_persist)
        params = {"account_ids": [checked], "check_spambot": False}
        if case == "admin":
            params["cross_owner"] = True
        op = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items) "
            "VALUES($1,'check_accounts_health','pending',$2::jsonb,1,0) RETURNING id",
            requester, json.dumps(params))
        try:
            await op_worker._process_pending(pool, None, slot_cap=1)
            task, = [task for task in op_worker._active_op_tasks if task.get_name() == f"op:{op}"]
            await asyncio.wait_for(asyncio.shield(task), 10)
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op) == "done"
            rows = await pool.fetch(
                "SELECT account_id,owner_id FROM account_health_history WHERE account_id=ANY($1::int[])",
                account_ids)
            assert {tuple(row) for row in rows} == ({(checked, owner), (peer, owner)} if peer is not None else set())
            assert loads == ([] if case == "admin" else [owner])
            if case in {"empty", "admin"}:
                assert not snapshot_queries
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op)
            await pool.execute("DELETE FROM account_health_history WHERE account_id=ANY($1::int[])", account_ids)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", account_ids)
            op_worker.init_op_worker_pool(None)
