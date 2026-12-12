"""Local queue→claim→terminal fixture for defensive account health; no Telegram."""
import ast
import asyncio
import json
import os
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
async def test_account_health_saved_outcomes_without_redundant_read(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    from database import db
    from services import account_manager as am, op_worker as worker

    owner = 95412231
    original = worker._run_op_task
    baseline = None
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")

    def forbidden(*_args, **_kwargs):
        pytest.fail("synthetic accounting test cannot open a Telegram session")

    async def no_notification(*_args, **_kwargs):
        return None

    async def finished_fixture(pool, _bot, oid, _owner, params):
        await pool.execute("UPDATE operation_queue SET done_items=$2 WHERE id=$1",
                           oid, params["progress"])
        return {"status": "done", "ok": params["progress"], "failed": 0}

    monkeypatch.setattr(am, "_make_client", forbidden)
    monkeypatch.setattr(db, "notify_if_enabled", no_notification)
    monkeypatch.setattr(worker, "_notify_operation_accepted", no_notification)
    monkeypatch.setattr(worker, "handler_for", lambda kind: finished_fixture)
    baseline_path = os.getenv("INFRAGRAM_HEALTH_FINISH_BASELINE")
    if baseline_path:
        source = ast.parse(Path(baseline_path).read_text())
        node = next(n for n in source.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == "_run_op_task")
        env = dict(vars(worker))
        exec(compile(ast.Module(body=[node], type_ignores=[]), baseline_path, "exec"), env)
        baseline = env["_run_op_task"]

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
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
        await pool.execute(
            "DELETE FROM operation_queue WHERE status IN ('pending','running')")

        ids = []

        class Metered:
            reads = 0

            def __init__(self, latency):
                self.latency = latency

            def __getattr__(self, key):
                return getattr(pool, key)

            async def fetchrow(self, query, *args, **kwargs):
                if "count(DISTINCT target)" in query and "FROM operation_log" in query:
                    self.reads += 1
                    if self.latency:
                        await asyncio.sleep(self.latency)
                return await pool.fetchrow(query, *args, **kwargs)

        async def one(run, *, kind="check_accounts_health", goal=3, progress=3,
                      journal=0, expected_status="done", expected_progress=3,
                      reads=0, latency=0):
            monkeypatch.setattr(worker, "_run_op_task", run)
            oid = await pool.fetchval("""
                INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,
                                            created_at,label)
                VALUES($1,$2,'pending',$3::jsonb,$4,0,clock_timestamp(),'Synthetic health close')
                RETURNING id
            """, owner, kind, json.dumps({"progress": progress}), goal)
            ids.append(oid)
            if journal:
                await pool.execute("""
                    INSERT INTO operation_log(op_id,step_num,target,status)
                    SELECT $1,n,'fixture-check-'||n,'ok' FROM generate_series(1,$2::int) t(n)
                """, oid, journal)
            meter = Metered(latency)
            await worker._process_pending(meter, None, slot_cap=1)
            task, = [t for t in worker._active_op_tasks if t.get_name() == f"op:{oid}"]
            await asyncio.wait_for(asyncio.shield(task), timeout=7)
            outcome = await pool.fetchrow("""
                SELECT status, done_items, result->>'status' AS result_status,
                       result->>'ok' AS result_success,
                       1000 * extract(epoch FROM (finished_at - created_at))::float AS elapsed_ms
                FROM operation_queue WHERE id=$1
            """, oid)
            assert tuple(outcome)[:4] == (expected_status, expected_progress, expected_status, str(progress))
            assert outcome["elapsed_ms"] >= 0 and meter.reads == reads
            return outcome["elapsed_ms"]

        try:
            await one(original)
            await one(original, progress=1, journal=3, reads=1)
            await one(original, progress=1, journal=2, reads=1, expected_status="partial",
                      expected_progress=1)
            await one(original, goal=0, reads=1)
            # The same old branch remains intact for any unrelated type.
            await one(original, kind="contacts_sync", reads=1)

            if baseline:
                for simulated in (0, .02):
                    old, new = [], []
                    for i in range(12):
                        ordering = [(baseline, old, 1), (original, new, 0)]
                        for fn, timings, reads in ordering if i % 2 == 0 else ordering[::-1]:
                            timings.append(await one(fn, reads=reads, latency=simulated))
                    print(f"HEALTH_QUEUE_TERMINAL synthetic_journal_rtt_ms={simulated*1000:g} "
                          f"old_p50_ms={median(old):.2f} new_p50_ms={median(new):.2f} n=12+12")
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=ANY($1::int[])", ids)
            worker.init_op_worker_pool(None)
