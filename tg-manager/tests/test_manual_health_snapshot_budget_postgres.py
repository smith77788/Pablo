"""A locked analytics snapshot must not delay the confirmed health result."""
import asyncio
import json

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", [None, "read", "write", "ack_loss", "combined_budget"])
async def test_health_result_settles_during_real_snapshot_lock(monkeypatch, blocked, migrated_local_dsn):
    # Own migrated database: a sibling fixture must not take this probe's only
    # slot before the snapshot lock is exercised.
    dsn = migrated_local_dsn

    from database import db
    from services import account_health, account_manager, op_worker

    owner, foreign = 9718423, 9718424
    snapshot_entered = asyncio.Event()
    budget = 0.6 if blocked == "combined_budget" else 0.25
    probes: list[int] = []
    statements: list[str] = []

    async def nothing(*args, **kwargs):
        return None

    def forbidden(*args, **kwargs):
        pytest.fail("snapshot timeout fixture must not call Telegram")

    async def probe(_session, *, _acc, check_spambot):
        assert not check_spambot
        probes.append(_acc["id"])
        return {"status": "active", "reason": "fixture known verdict", "restriction_checked": True}

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(db, "notify_if_enabled", nothing)
    monkeypatch.setattr(op_worker, "_notify_operation_accepted", nothing)
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setattr(account_manager, "check_account_status_full", probe)
    monkeypatch.setattr(account_health, "_health_cache", {})
    # Only timeout cases need a short test budget. The normal readback and
    # lost-ack control must have time to execute PostgreSQL under CI load.
    if blocked in {"read", "write", "combined_budget"}:
        monkeypatch.setattr(op_worker, "_MANUAL_HEALTH_SNAPSHOT_BUDGET_S", budget)

    async with asyncpg.create_pool(dsn, min_size=1, max_size=5) as pool:
        # Normally installed by the Mini App startup, not file migrations (see PR #514).
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")

        class Meter:
            def __getattr__(self, key):
                return getattr(pool, key)

            def before(self, sql):
                if "AS has_active_warmup" in sql:
                    statements.append("read")
                    if blocked == "read":
                        snapshot_entered.set()
                if "INSERT INTO account_health_history" in sql:
                    statements.append("write")
                    if blocked == "write":
                        snapshot_entered.set()

            async def fetch(self, sql, *args, **kwargs):
                self.before(sql)
                if blocked == "combined_budget" and "AS has_active_warmup" in sql:
                    await asyncio.sleep(budget * 0.64)
                return await pool.fetch(sql, *args, **kwargs)

            async def execute(self, sql, *args, **kwargs):
                self.before(sql)
                if blocked == "combined_budget" and "INSERT INTO account_health_history" in sql:
                    await asyncio.sleep(budget * 0.64)
                tag = await pool.execute(sql, *args, **kwargs)
                if blocked == "ack_loss" and "INSERT INTO account_health_history" in sql:
                    raise OSError("fixture connection lost after committed snapshot")
                return tag

            async def fetchval(self, sql, *args, **kwargs):
                self.before(sql)
                return await pool.fetchval(sql, *args, **kwargs)

            async def fetchrow(self, sql, *args, **kwargs):
                self.before(sql)
                return await pool.fetchrow(sql, *args, **kwargs)

        accounts = []
        op = task = tx = None
        op_worker.init_op_worker_pool(pool)

        async def account(name, uid, active):
            aid = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status) "
                "VALUES($1,$2,$2,$3,'fixture_previous_verdict') RETURNING id",
                uid, f"fixture-snapshot-budget-{name}", active,
            )
            accounts.append(aid)
            return aid

        # Separate PostgreSQL connection: its lock survives cancellation or
        # reset of the pooled analytics query and remains held until asserted.
        locker = await asyncpg.connect(dsn)
        try:
            checked = await account("checked", owner, True)
            peer = await account("peer", owner, True)
            await account("inactive", owner, False)
            await account("foreign", foreign, True)
            op = await pool.fetchval(
                "INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items) "
                "VALUES($1,'check_accounts_health','pending',$2::jsonb,1,0) RETURNING id",
                owner, json.dumps({"account_ids": [checked], "check_spambot": False}),
            )
            if blocked in {"read", "write"}:
                tx = locker.transaction()
                await tx.start()
                # The read lock targets a relation the verdict path does not
                # use. The write lock conflicts with INSERT but permits SELECT.
                await locker.execute(
                    "LOCK TABLE account_warmup_plans IN ACCESS EXCLUSIVE MODE" if blocked == "read" else
                    "LOCK TABLE account_health_history IN SHARE MODE",
                )
            await op_worker._process_pending(Meter(), None, slot_cap=1)
            task, = [t for t in op_worker._active_op_tasks if t.get_name() == f"op:{op}"]
            if blocked in {"read", "write"}:
                await asyncio.wait_for(snapshot_entered.wait(), 2)
                done, _pending = await asyncio.wait({task}, timeout=2)
                assert task in done, "analytics held the durable operation result while its DB lock was held"
            await asyncio.wait_for(asyncio.shield(task), 5)
            receipt = await pool.fetchrow(
                "SELECT status,total_items,done_items,result,finished_at FROM operation_queue WHERE id=$1",
                op,
            )
            assert tuple(receipt)[:3] == ("done", 1, 1) and receipt["finished_at"] is not None
            result = json.loads(receipt["result"])
            assert result["checked"] == 1 and result["status_counts"] == {"active": 1}
            assert probes == [checked]
            assert await pool.fetchval("SELECT acc_status FROM tg_accounts WHERE id=$1", checked) == "active"
            journal = await pool.fetch(
                "SELECT status,message FROM operation_log WHERE op_id=$1", op,
            )
            assert len(journal) == 1 and journal[0]["status"] == "ok"
            assert "fixture known verdict" in journal[0]["message"]
            if blocked in {"read", "write"}:
                assert result["history_snapshot"] == "unconfirmed"
                assert statements == (["read"] if blocked == "read" else ["read", "write"])
                assert await pool.fetchval(
                    "SELECT count(*) FROM account_health_history WHERE account_id=ANY($1::int[])", accounts,
                ) == 0
                await tx.rollback()
                tx = None
                # The blocked write must not complete after the terminal
                # receipt (or be launched again as an unsupervised retry).
                assert await pool.fetchval(
                    "SELECT count(*) FROM account_health_history WHERE account_id=ANY($1::int[])", accounts,
                ) == 0
            elif blocked == "combined_budget":
                assert result["history_snapshot"] == "unconfirmed"
                assert statements == ["read", "write"]
                assert await pool.fetchval(
                    "SELECT count(*) FROM account_health_history WHERE account_id=ANY($1::int[])", accounts,
                ) == 0
            else:
                if blocked == "ack_loss":
                    assert result["history_snapshot"] == "unconfirmed"
                else:
                    assert "history_snapshot" not in result
                assert statements == ["read", "write"]
                rows = await pool.fetch(
                    "SELECT account_id,owner_id FROM account_health_history WHERE account_id=ANY($1::int[])",
                    accounts,
                )
                assert len(rows) == 2
                assert {tuple(r) for r in rows} == {(checked, owner), (peer, owner)}
        finally:
            if tx is not None:
                await tx.rollback()
            if task is not None:
                await asyncio.wait_for(asyncio.shield(task), 5)
            await locker.close()
            if op is not None:
                await pool.execute("DELETE FROM operation_queue WHERE id=$1", op)
            await pool.execute("DELETE FROM account_health_history WHERE account_id=ANY($1::int[])", accounts)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", accounts)
            op_worker.init_op_worker_pool(None)
