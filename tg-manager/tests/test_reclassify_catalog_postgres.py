"""Actual queue admission + handler on disposable PG. No Telegram or external calls."""
import ast
import asyncio
import json
import math
import os
from pathlib import Path
from statistics import median
import time
from urllib.parse import urlsplit

import asyncpg
import pytest

OWNER, OUTSIDER = 95337101, 95337102
BASE = 820001


class Meter:
    def __init__(self, pool):
        self.pool = pool
        self.meta = []

    def __getattr__(self, name):
        return getattr(self.pool, name)

    async def execute(self, sql, *args, **kwargs):
        start = time.perf_counter()
        status = await self.pool.execute(sql, *args, **kwargs)
        if "UPDATE managed_channels AS c" in sql:
            self.meta.append((1, int(status.split()[-1]), (time.perf_counter()-start)*1000))
        return status

    async def executemany(self, sql, rows, **kwargs):
        start = time.perf_counter()
        result = await self.pool.executemany(sql, rows, **kwargs)
        if "UPDATE managed_channels" in sql and "title" in sql:
            self.meta.append((len(rows), len(rows), (time.perf_counter()-start)*1000))
        return result


def load_old(worker):
    path = os.getenv("INFRAGRAM_RECLASSIFY_BASELINE")
    if not path:
        return None
    source = Path(path).read_text()
    node = next(n for n in ast.parse(source).body
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "_exec_reclassify_channels")
    namespace = dict(vars(worker))
    code = ast.Module(body=[node], type_ignores=[])
    exec(compile(code, path, "exec"), namespace)
    return namespace[node.name]


def summary(values):
    return {"p50": round(median(values), 2),
            "p95": round(sorted(values)[math.ceil(len(values)*.95)-1], 2)}


@pytest.mark.asyncio
async def test_owner_catalog_refresh_queue_to_terminal(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable full-schema PG required")
    if urlsplit(dsn).hostname not in {"127.0.0.1", "::1", "localhost"}:
        pytest.fail("local disposable PG only")
    from database import db
    from services import account_manager, operation_bus, op_worker as w, session_simulator

    async def no_notice(*_args, **_kwargs):
        return False

    def unexpected_external(*_args, **_kwargs):
        pytest.fail("live client construction not permitted")

    # The instrumented handler gets only recorded synthetic reads; an
    # accidental new client attempt fails rather than running in this test.
    monkeypatch.setattr(db, "notify_if_enabled", no_notice)
    monkeypatch.setattr(account_manager, "_make_client", unexpected_external)
    seen = []
    pauses = []
    dialogs = {}

    async def fake_dialogs(_session, *, limit, _acc):
        assert limit == 300 and _acc["owner_id"] == OWNER
        seen.append(_acc["id"])
        return dialogs[_acc["id"]]

    async def fake_pause(*args):
        pauses.append(args)
        # Deliberately excluded from service comparison; separately recorded.
        return None

    monkeypatch.setattr(account_manager, "get_dialogs", fake_dialogs)
    monkeypatch.setattr(account_manager, "get_channels_full_info", unexpected_external)
    monkeypatch.setattr(session_simulator, "short_pause", fake_pause)
    original_dispatch = w.handler_for
    candidate = w._exec_reclassify_channels
    baseline = load_old(w)
    stats = []
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        meter = Meter(pool)
        w.init_op_worker_pool(meter)
        try:
            for n in (299, 2392) if baseline else (299,):
                await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
                await pool.execute("DELETE FROM managed_channels WHERE owner_id=ANY($1::bigint[])", [OWNER, OUTSIDER])
                await pool.execute("DELETE FROM tg_accounts WHERE owner_id=ANY($1::bigint[])", [OWNER, OUTSIDER])
                acc_ids = []
                dialogs.clear()
                for a in range(n//299):
                    aid = await pool.fetchval("""
                        INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
                        VALUES($1,$2,'synthetic fixture',true,'active') RETURNING id
                    """, OWNER, f"fixture-catalog-{a}")
                    acc_ids.append(aid)
                    await pool.execute("""
                        INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,username,members_count,type,access_hash)
                        SELECT $1,$2,$3+i,'Old','legacy',1,'channel',1 FROM generate_series(0,298) s(i)
                    """, OWNER, aid, BASE+a*299)
                    dialogs[aid] = [
                        {"id": BASE+a*299+i, "title": "Fresh" if i%2==0 else None,
                         "username": "" if i%2==0 else "legacy", "members": 12,
                         "access_hash": 7, "type": "channel", "is_admin": True}
                        for i in range(299)
                    ]
                foreign = await pool.fetchval("""
                    INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
                    VALUES($1,'fixture-catalog-foreign','synthetic fixture',true,'active') RETURNING id
                """, OUTSIDER)
                await pool.execute("""
                    INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,username,members_count,type,access_hash)
                    VALUES($1,$2,$3,'Foreign','untouched',19,'group',11)
                """, OUTSIDER, foreign, BASE)

                async def attempt(handler, dirty):
                    if dirty:
                        await pool.execute("""
                            UPDATE managed_channels SET title='Old', username='legacy',members_count=1,
                                type='channel',access_hash=1 WHERE owner_id=$1
                        """, OWNER)
                    seen.clear()
                    pauses.clear()
                    meter.meta.clear()
                    def dispatch_fixture(kind):
                        return handler if kind == "reclassify_channels" else original_dispatch(kind)
                    monkeypatch.setattr(w, "handler_for", dispatch_fixture)
                    op_id = await operation_bus.submit(meter, OWNER, "reclassify_channels",
                                                       {"prune": False}, total_items=len(acc_ids),
                                                       bypass_plan_check=True, dedup_window_sec=0)
                    start = time.perf_counter()
                    await w._process_pending(meter, None)
                    dispatched = (time.perf_counter()-start)*1000
                    task, = [t for t in w._active_op_tasks if t.get_name()==f"op:{op_id}"]
                    await asyncio.wait_for(asyncio.shield(task), 10)
                    final = await pool.fetchrow("""
                        SELECT status, result, done_items,
                        1000*EXTRACT(EPOCH FROM (started_at-created_at))::float AS queue_ms,
                        1000*EXTRACT(EPOCH FROM (finished_at-started_at))::float AS service_ms
                        FROM operation_queue WHERE id=$1
                    """, op_id)
                    assert final["status"] == "done", dict(final)
                    result = json.loads(final["result"])
                    assert result["refreshed"] == (n if dirty or handler is baseline else 0)
                    assert result["foreign_removed"] == 0
                    assert len(seen)==len(acc_ids) and set(seen)==set(acc_ids)
                    assert pauses==[(1.0,2.5)]*(len(acc_ids)-1)
                    assert await pool.fetchval("""
                        SELECT count(*) FROM tg_accounts
                        WHERE owner_id=$1 AND (in_operation OR op_lease_owner IS NOT NULL)
                    """, OWNER) == 0
                    phase, = meter.meta
                    return dict(queue=final["queue_ms"], claim_turn=dispatched, service=final["service_ms"],
                                statements=phase[0], rewritten=phase[1], stage=phase[2])

                if baseline:
                    for dirty in (True, False):
                        repetitions = 10
                        paired = {"old": [], "new": []}
                        for j in range(repetitions):
                            order = (("old",baseline),("new",candidate))
                            for name, handler in (order if j%2==0 else order[::-1]):
                                measured = await attempt(handler,dirty)
                                assert measured["statements"] == (n if name == "old" else 1)
                                assert measured["rewritten"] == (n if name == "old" or dirty else 0)
                                paired[name].append(measured)
                        stats.append({"cards":n,"changed":dirty,"variants": {
                            name: {metric:summary([row[metric] for row in rows])
                                   for metric in rows[0]} for name,rows in paired.items()
                        }})
                else:
                    changed = await attempt(candidate,True)
                    repeat = await attempt(candidate,False)
                    assert changed["statements"]==repeat["statements"]==1
                    assert changed["rewritten"]==n and repeat["rewritten"]==0
                first,second = await pool.fetch("""
                    SELECT title,username,members_count,type,access_hash FROM managed_channels
                    WHERE owner_id=$1 ORDER BY channel_id LIMIT 2
                """, OWNER)
                assert tuple(first)==("Fresh","",12,"channel",7)
                assert tuple(second)==("Old","legacy",12,"channel",7)
                other = await pool.fetchrow("""
                    SELECT title,username,members_count,type,access_hash FROM managed_channels WHERE owner_id=$1
                """, OUTSIDER)
                assert tuple(other)==("Foreign","untouched",19,"group",11)
            if stats:
                print("CATALOG_BENCH",json.dumps(stats,ensure_ascii=False))
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
            await pool.execute("DELETE FROM managed_channels WHERE owner_id=ANY($1::bigint[])", [OWNER, OUTSIDER])
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=ANY($1::bigint[])", [OWNER, OUTSIDER])
            w.init_op_worker_pool(None)
