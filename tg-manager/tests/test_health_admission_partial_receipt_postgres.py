"""Durable health receipt when the isolated PostgreSQL admission read fails."""
import asyncio
import json
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["first-read", "after-one"])
async def test_health_read_refusal_is_explained_in_persisted_partial_receipt(
    monkeypatch, migrated_test_dsn, phase,
):
    assert urlsplit(migrated_test_dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    from database import db
    from services import account_manager, op_worker as worker

    owner = 2050060011
    probes = []
    admission_reads = []

    async def no_send(*_args, **_kwargs):
        return None

    def forbidden(*_args, **_kwargs):
        pytest.fail("health receipt test cannot open a Telegram session")

    async def probe(_session, *, _acc, check_spambot):
        assert not check_spambot
        probes.append(_acc["id"])
        return {"status": "active", "restriction_checked": True}

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(worker, "_health_check_parallel", lambda: 1)
    monkeypatch.setattr(worker, "_notify_operation_accepted", no_send)
    monkeypatch.setattr(db, "notify_if_enabled", no_send)
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setattr(account_manager, "check_account_status_full", probe)

    async with asyncpg.create_pool(migrated_test_dsn, min_size=1, max_size=5) as pool:
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")

        class FailingAdmission:
            def __getattr__(self, key):
                return getattr(pool, key)

            async def fetchrow(self, sql, *args, **kwargs):
                if sql == worker._HEALTH_PROBE_ADMISSION:
                    admission_reads.append("initial")
                    if phase == "first-read":
                        raise asyncpg.PostgresConnectionError("fixture internal detail")
                elif sql == worker._HEALTH_PROBE_CURRENT:
                    admission_reads.append("current")
                    if len(probes) == 1:
                        raise asyncpg.PostgresConnectionError("fixture internal detail")
                return await pool.fetchrow(sql, *args, **kwargs)

        accounts = []
        op = None
        previous = worker._db_pool
        worker.init_op_worker_pool(pool)
        try:
            for i in range(2):
                acc_id = await pool.fetchval(
                    """INSERT INTO tg_accounts(owner_id,phone,session_str,acc_status)
                       VALUES($1,$2,$2,'unknown') RETURNING id""",
                    owner, f"fixture-health-partial-{i}",
                )
                accounts.append(acc_id)
            op = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items)
                   VALUES($1,'check_accounts_health','pending',$2::jsonb,2,0) RETURNING id""",
                owner, json.dumps({"account_ids": accounts, "check_spambot": False}),
            )
            await worker._process_pending(FailingAdmission(), None, slot_cap=1)
            task, = [t for t in worker._active_op_tasks if t.get_name() == f"op:{op}"]
            await asyncio.wait_for(asyncio.shield(task), 7)
            row = await pool.fetchrow(
                "SELECT status,total_items,done_items,result,finished_at FROM operation_queue WHERE id=$1", op,
            )
            expected = int(phase == "after-one")
            assert (row["status"], row["total_items"], row["done_items"]) == ("partial", 2, expected)
            assert row["finished_at"] is not None
            result = json.loads(row["result"])
            assert result["status"] == "partial"
            assert "допуск" in result.get("summary", "").lower()
            assert f"Начато проверок: {expected}" in result["summary"]
            assert result["checked"] == expected
            assert "fixture internal detail" not in json.dumps(result)
            assert len(probes) == expected
            assert admission_reads == (["initial", "current", "current"] if expected else ["initial"])
            journal = await pool.fetch("SELECT status FROM operation_log WHERE op_id=$1", op)
            assert [j["status"] for j in journal] == (["ok"] if expected else [])
            assert await pool.fetchval(
                "SELECT count(*) FROM tg_accounts WHERE id=ANY($1::int[]) AND acc_status='active'",
                accounts,
            ) == expected
        finally:
            if op is not None:
                await pool.execute("DELETE FROM operation_queue WHERE id=$1", op)
            if accounts:
                await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", accounts)
            worker.init_op_worker_pool(previous)
