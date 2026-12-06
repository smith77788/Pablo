"""Late health observations cannot write account state or another attempt's receipts."""
import ast
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["healthy", "reactivate", "weak_restricted", "auth", "weak",
                                 "toggle", "toggle_back", "replace_session", "newer_verdict",
                                 "stop_account", "lost_lease", "owner_move", "cancel", "pause", "defer",
                                 "approval", "successor", "admin", "db_save_down", "db_log_down", "db_lost_ack"])
async def test_actual_health_worker_persists_only_current_verdict(monkeypatch, case):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("local disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    from database import db
    from services import account_health, account_health_verdict, account_manager as am, op_worker as worker, operation_bus

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(db, "notify_if_enabled", nothing)
    monkeypatch.setattr(worker, "_notify_operation_accepted", nothing)
    monkeypatch.setattr(account_health, "load_from_db", nothing)
    monkeypatch.setattr(account_health, "_persist_health_snapshots", nothing)

    def forbidden(*args, **kwargs):
        pytest.fail("health persistence fixture must never contact Telegram")

    monkeypatch.setattr(am, "_make_client", forbidden)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        worker.init_op_worker_pool(pool)
        own, requester = 9717233, 9717233
        if case == "admin":
            requester = 9717234
        initially_inactive = case in {"reactivate", "weak_restricted"}
        initial_status = "spamblock" if case == "weak_restricted" else "some_previous_verdict"
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,status_reason,status_checked_at) "
            "VALUES($1,'fixture-health-cas','synthetic-session-v1',$2,$3,'old',now()-interval '1 day') RETURNING id",
            own, not initially_inactive, initial_status)
        params = {"account_ids": [aid], "check_spambot": False}
        if case == "admin":
            params["cross_owner"] = True
        oid = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,label) "
            "VALUES($1,'check_accounts_health','pending',$2::jsonb,1,0,'Synthetic health fence') RETURNING id",
            requester, json.dumps(params))
        calls = 0

        async def probe(*args, **kwargs):
            nonlocal calls
            calls += 1
            if case in {"toggle", "toggle_back"}:
                await pool.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", aid)
                if case == "toggle_back":
                    await pool.execute("UPDATE tg_accounts SET is_active=TRUE WHERE id=$1", aid)
            elif case == "owner_move":
                await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", aid, own+1)
            elif case == "replace_session":
                await pool.execute("UPDATE tg_accounts SET session_str='synthetic-session-v2' WHERE id=$1", aid)
            elif case == "newer_verdict":
                await pool.execute("UPDATE tg_accounts SET acc_status='frozen',status_reason='newer' WHERE id=$1", aid)
            elif case == "stop_account":
                await pool.execute("UPDATE operation_queue SET params=jsonb_set(params,'{stopped_account_ids}',jsonb_build_array($2::int)) WHERE id=$1",oid,aid)
            elif case == "lost_lease":
                await pool.execute(
                    "UPDATE tg_accounts SET op_lease_owner='other-worker',op_lease_until=now()+interval '1 min' WHERE id=$1",
                    aid)
            elif case == "cancel":
                assert await operation_bus.cancel(pool, oid, requester)
            elif case == "pause":
                await pool.execute("UPDATE operation_queue SET pause_requested=TRUE WHERE id=$1", oid)
            elif case == "defer":
                await pool.execute("UPDATE operation_queue SET scheduled_for=now()+interval '1 day' WHERE id=$1", oid)
            elif case == "approval":
                await pool.execute("UPDATE operation_queue SET requires_approval=TRUE WHERE id=$1", oid)
            elif case == "successor":
                await pool.execute("UPDATE operation_queue SET claimed_by='successor',started_at=clock_timestamp() WHERE id=$1", oid)
            if case == "auth":
                return {"status":"session_expired","auth_error":True,"reason":"fixture auth"}
            return {"status":"active","reason":"fixture verdict",
                    "restriction_checked":case not in {"weak", "weak_restricted"},
                    "profile":{"is_premium":True,"has_photo":True}}

        monkeypatch.setattr(am, "check_account_status_full", probe)

        baseline = os.getenv("INFRAGRAM_HEALTH_VERDICT_ROLLBACK_REPRO")
        if baseline and case == "toggle":
            raw = Path(baseline).read_text()
            old = next(n for n in ast.parse(raw).body
                       if isinstance(n, ast.AsyncFunctionDef) and n.name == "_exec_check_accounts_health")
            namespace = dict(vars(worker))
            exec(compile(ast.Module(body=[old], type_ignores=[]), baseline, "exec"), namespace)
            monkeypatch.setattr(worker, "handler_for", lambda kind: namespace["_exec_check_accounts_health"])

        class Witness:
            writes = 0

            def __getattr__(self, key):
                return getattr(pool, key)

            async def fetchrow(self, sql, *args, **kw):
                if sql == account_health_verdict._SAVE:
                    self.writes += 1
                    if case == "db_save_down":
                        raise OSError("synthetic unavailable account write")
                row = await pool.fetchrow(sql, *args, **kw)
                if sql == account_health_verdict._SAVE and case == "db_lost_ack":
                    raise OSError("synthetic disconnect after committed response")
                return row

        try:
            if case == "db_log_down":
                # Real database statement failure at the journal, not a mock
                # before the account update. The account and counter must roll back.
                await pool.execute("""
                    CREATE FUNCTION fixture_reject_health_verdict_journal()
                    RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        IF NEW.op_id = TG_ARGV[0]::bigint THEN
                            RAISE EXCEPTION 'synthetic journal write rejection';
                        END IF;
                        RETURN NEW;
                    END $$;
                """)
                await pool.execute(
                    "CREATE TRIGGER fixture_health_reject_log BEFORE INSERT ON operation_log "
                    "FOR EACH ROW EXECUTE FUNCTION fixture_reject_health_verdict_journal('%d')" % oid
                )
            observed = Witness()
            await worker._process_pending(observed, None, slot_cap=1)
            task, = [t for t in worker._active_op_tasks if t.get_name()==f"op:{oid}"]
            await asyncio.wait_for(asyncio.shield(task), 10)
            assert calls == 1
            local = await pool.fetchrow(
                "SELECT owner_id,is_active,acc_status,status_reason,is_premium,has_photo FROM tg_accounts WHERE id=$1", aid)
            receipt = await pool.fetchrow("SELECT status,done_items,result,claimed_by FROM operation_queue WHERE id=$1",oid)
            journal = await pool.fetch("SELECT status,message FROM operation_log WHERE op_id=$1",oid)
            deferred = {"cancel":"cancelled", "pause":"paused", "defer":"pending",
                        "approval":"waiting_approval", "successor":"running"}
            if case in deferred:
                assert tuple(receipt)[:2] == (deferred[case], 0)
                assert not journal and local["acc_status"]==initial_status and local["is_premium"] is not True
                if case == "successor":
                    assert receipt["claimed_by"]=="successor" and receipt["result"] is None
                return
            result=json.loads(receipt["result"])
            if baseline and case == "toggle":
                assert local["is_active"] is False and result["status"]=="partial", (
                    "previous worker overwrote the owner's disable and reported completion")
            assert observed.writes == 1
            if case in {"toggle", "toggle_back", "replace_session", "newer_verdict", "stop_account", "lost_lease", "owner_move"}:
                assert tuple(receipt)[:2] == ("partial",1), result
                assert result["superseded"]==result["unchanged"]==1 and result["status_counts"]=={"superseded":1}
                assert journal[0]["status"]=="skipped" and "fixture verdict" not in journal[0]["message"]
                assert local["acc_status"]==("frozen" if case=="newer_verdict" else initial_status)
                assert local["is_active"] == (case!="toggle")
                assert local["is_premium"] is not True
            elif case in {"db_save_down", "db_log_down"}:
                assert tuple(receipt)[:2] == ("partial",0), result
                assert result["save_unavailable"]==1 and result["status_counts"]=={"save_unavailable":1}
                assert not journal and not local["is_premium"] and local["acc_status"]==initial_status
            elif case == "db_lost_ack":
                assert tuple(receipt)[:2] == ("partial",1), result
                assert result["save_unavailable"] == 1
                assert len(journal)==1 and journal[0]["status"]=="ok" and local["is_premium"] is True
            else:
                assert tuple(receipt)[:2] == ("done",1), result
                assert result["superseded"]==result["save_unavailable"]==0
                assert local["acc_status"] == (
                    "session_expired" if case=="auth" else initial_status if case in {"weak", "weak_restricted"} else "active")
                assert local["is_active"] is (case not in {"auth","weak_restricted"})
                assert local["owner_id"]==own
                if case != "auth":
                    assert local["is_premium"] is True and local["has_photo"] is True
                assert result["reactivated"] == (1 if case=="reactivate" else 0)
        finally:
            if case == "db_log_down":
                await pool.execute("DROP TRIGGER IF EXISTS fixture_health_reject_log ON operation_log; "
                                   "DROP FUNCTION IF EXISTS fixture_reject_health_verdict_journal()")
            await pool.execute("DELETE FROM operation_queue WHERE id=$1",oid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1",aid)
            worker.init_op_worker_pool(None)
