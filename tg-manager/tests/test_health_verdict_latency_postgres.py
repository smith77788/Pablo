"""Paired, synthetic queue-to-durable-result timing on migrated PostgreSQL.

For the read-only preflight comparison, pass the canonical previous worker
source via INFRAGRAM_HEALTH_PREFLIGHT_BASELINE in place of the verdict baseline.
The +5ms variant delays only account selection statements in this mode.
"""
import ast
import asyncio
import json
import os
from pathlib import Path
from statistics import median, quantiles
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
async def test_paired_health_verdict_latency(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    preflight_path = os.getenv("INFRAGRAM_HEALTH_PREFLIGHT_BASELINE")
    verdict_path = os.getenv("INFRAGRAM_HEALTH_VERDICT_BASELINE")
    preflight = bool(preflight_path)
    prior_path = preflight_path or verdict_path
    if not dsn or not prior_path:
        pytest.skip("disposable PostgreSQL and exact previous source required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    import importlib.util
    import sys
    import services
    from database import db
    from services import account_health_verdict, account_manager, op_worker

    prior_store = None
    prior_store_path = os.getenv("INFRAGRAM_HEALTH_VERDICT_BASELINE_STORE")
    if preflight:
        assert not verdict_path and not prior_store_path, "use only the preflight baseline in this mode"
    if prior_store_path:
        name = "_fixture_previous_health_store"
        spec = importlib.util.spec_from_file_location(name, prior_store_path)
        prior_store = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, prior_store)
        spec.loader.exec_module(prior_store)

    source = ast.parse(Path(prior_path).read_text())
    previous = [node for node in source.body if isinstance(node, ast.AsyncFunctionDef)
                and node.name in {"_exec_check_accounts_health", "_run_op_task"}]
    assert len(previous) == 2
    namespace = dict(vars(op_worker))
    exec(compile(ast.Module(body=previous, type_ignores=[]), prior_path, "exec"), namespace)
    old, old_run = namespace["_exec_check_accounts_health"], namespace["_run_op_task"]
    new, new_run = op_worker._exec_check_accounts_health, op_worker._run_op_task
    owner, size = 9717299, 25
    rounds = 48 if preflight else 12

    async def noop(*args, **kwargs):
        return None

    def forbidden(*args, **kwargs):
        pytest.fail("synthetic benchmark cannot contact Telegram")

    calls = []

    async def probe(session, **kwargs):
        assert session.startswith("synthetic-health-bench-")
        calls.append(kwargs["_acc"]["id"])
        return {"status": "active", "reason": "fixture healthy", "restriction_checked": True,
                "profile": {"is_premium": True, "has_photo": True}}

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    monkeypatch.setattr(account_manager, "check_account_status_full", probe)
    monkeypatch.setattr(db, "notify_if_enabled", noop)
    monkeypatch.setattr(op_worker, "_notify_operation_accepted", noop)
    # Leave DB-only owner snapshots active, exactly as in production.

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        op_worker.init_op_worker_pool(pool)
        original_dispatch = op_worker.handler_for
        ids, op_ids = [], []

        class Meter:
            def __init__(self, delay):
                self.counts = {"account": 0, "journal": 0}
                if preflight:
                    self.counts["selection"] = 0
                self.delay = delay

            def __getattr__(self, name):
                return getattr(pool, name)

            async def _run(self, method, sql, args, kwargs):
                text = " ".join(sql.split())
                if preflight and (
                    text.startswith("SELECT COUNT(*) FROM tg_accounts WHERE id = ANY")
                    or (text.startswith("SELECT a.id, a.owner_id, a.health_state_revision, a.session_str")
                        and "WHERE a.id = ANY($1::bigint[]) AND a.owner_id=$2" in text)
                    or "health_owner_scope" in text
                ):
                    category = "selection"
                elif (sql == account_health_verdict._SAVE or (prior_store and sql == prior_store._SAVE)
                    or text.startswith(("UPDATE tg_accounts SET is_premium=",
                                        "UPDATE tg_accounts SET acc_status="))):
                    category = "account"
                elif ((prior_store and sql == prior_store.RECORD_SQL)
                      or text.startswith(("INSERT INTO operation_log(op_id, step_num, target, status, message)",
                                          "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1"))):
                    category = "journal"
                else:
                    category = None
                if category:
                    self.counts[category] += 1
                    if self.delay and ((category == "selection") == preflight):
                        await asyncio.sleep(self.delay)
                return await method(sql, *args, **kwargs)

            async def execute(self, sql, *args, **kwargs):
                return await self._run(pool.execute, sql, args, kwargs)

            async def fetchrow(self, sql, *args, **kwargs):
                return await self._run(pool.fetchrow, sql, args, kwargs)

            async def fetch(self, sql, *args, **kwargs):
                return await self._run(pool.fetch, sql, args, kwargs)

            async def fetchval(self, sql, *args, **kwargs):
                return await self._run(pool.fetchval, sql, args, kwargs)

        async def trial(handler, latency):
            await pool.execute(
                "UPDATE tg_accounts SET is_active=TRUE,acc_status='active',status_reason='before',"
                "status_checked_at=now()-interval '1 day',is_premium=FALSE,has_photo=FALSE "
                "WHERE id=ANY($1::int[])", ids)
            calls.clear()
            oid = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,created_at)
                   VALUES($1,'check_accounts_health','pending',$2::jsonb,$3,0,clock_timestamp()) RETURNING id""",
                owner, json.dumps({"account_ids": ids, "check_spambot": False}), size)
            op_ids.append(oid)
            dispatch = lambda kind: handler if kind == "check_accounts_health" else original_dispatch(kind)
            monkeypatch.setattr(op_worker, "handler_for", dispatch)
            namespace["handler_for"] = dispatch
            monkeypatch.setattr(op_worker, "_run_op_task", old_run if handler is old else new_run)
            meter = Meter(latency)
            with monkeypatch.context() as fixture:
                if handler is old and prior_store is not None:
                    fixture.setattr(services, "account_health_verdict", prior_store)
                await op_worker._process_pending(meter, None, slot_cap=1)
                task, = [task for task in op_worker._active_op_tasks if task.get_name() == f"op:{oid}"]
                await asyncio.wait_for(asyncio.shield(task), 15)
            row = await pool.fetchrow("""SELECT status,done_items,result,
                1000*extract(epoch FROM (finished_at-created_at))::float AS ms
                FROM operation_queue WHERE id=$1""", oid)
            assert row["ms"] >= 0 and (row["status"], row["done_items"]) == ("done", size)
            result = json.loads(row["result"])
            assert (result["checked"], result["status_counts"], result["unchanged"],
                    result["deactivated"], result["reactivated"]) == (size, {"active": size}, 0, 0, 0)
            assert sorted(calls) == sorted(ids)
            records = [tuple(r) for r in await pool.fetch(
                "SELECT step_num,target,status,message FROM operation_log WHERE op_id=$1 ORDER BY step_num", oid)]
            assert [r[0] for r in records] == list(range(1, size + 1))
            records = sorted(r[1:] for r in records)  # SQL account selection has no ORDER BY
            states = [tuple(r) for r in await pool.fetch(
                "SELECT id,is_active,acc_status,status_reason,is_premium,has_photo FROM tg_accounts "
                "WHERE id=ANY($1::int[]) ORDER BY id", ids)]
            assert all(r[1:] == (True, "active", "fixture healthy", True, True) for r in states)
            if preflight:
                expected = {"account": size, "journal": 0,
                            "selection": 2 if handler is old else 1}
            else:
                writes = ((1, 1) if prior_store is not None else (3, 2)) if handler is old else (1, 0)
                expected = {"account": size * writes[0], "journal": size * writes[1]}
            assert meter.counts == expected
            # These are the same health writer in the preflight comparison, so
            # every persisted result field except elapsed time must agree.
            ignored = {"duration_s"}
            if not preflight:  # Historical verdict stores have different fields.
                ignored.update({"summary", "save_unavailable", "superseded", "journal_unavailable"})
            comparable = {k: v for k, v in result.items() if k not in ignored}
            return row["ms"], (comparable, records, states), meter.counts

        def observations(values):
            return {"p50_ms": round(median(values), 3),
                    "p95_ms": round(quantiles(values, n=20, method="inclusive")[-1], 3)}

        try:
            for i in range(size):
                ids.append(await pool.fetchval(
                    "INSERT INTO tg_accounts (owner_id,phone,first_name,session_str) VALUES($1,$2,$3,$4) RETURNING id",
                    owner, f"fixture-health-bench-{i}", f"Fixture {i:02}", f"synthetic-health-bench-{i}"))
            await trial(old, 0)
            await trial(new, 0)
            for latency in (0, 0.005):
                readings = {"prior": [], "current": []}
                counts = {}
                for i in range(rounds):
                    order = (("prior", old), ("current", new))
                    evidence = []
                    for name, fn in (order if i % 2 == 0 else order[::-1]):
                        ms, result, counts[name] = await trial(fn, latency)
                        readings[name].append(ms)
                        evidence.append(result)
                    assert evidence[0] == evidence[1]
                label = "HEALTH_PREFLIGHT_PAIRED" if preflight else "HEALTH_VERDICT_PAIRED"
                print(label, json.dumps({"cohort": size, "paired_rounds": rounds,
                      "added_ms_per_changed_sql": latency*1000, "sql_counts_per_operation": counts,
                      "created_to_finished": {k: observations(v) for k,v in readings.items()}}))
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=ANY($1::int[])", op_ids)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", ids)
            op_worker.init_op_worker_pool(None)
