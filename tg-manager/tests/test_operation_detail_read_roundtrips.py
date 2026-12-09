"""Owner-scoped HTTP read-model parity and controlled round-trip benchmark."""
import asyncio
from datetime import UTC, datetime, timedelta
import importlib.util
import os
from statistics import median
import time
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import asyncpg
import pytest

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token

OWNER, FOREIGN = 947610908, 947610909
SECRET = "operation-detail-benchmark-only"


class MeasuredPool:
    def __init__(self, pool, latency):
        self.pool, self.latency = pool, latency
        self.queries = []

    async def fetchrow(self, sql, *args):
        self.queries.append(sql)
        await asyncio.sleep(self.latency)
        return await self.pool.fetchrow(sql, *args)

    async def fetch(self, sql, *args):
        self.queries.append(sql)
        await asyncio.sleep(self.latency)
        return await self.pool.fetch(sql, *args)


def _app(module, pool):
    app = web.Application()
    module.setup_routes(app, pool)
    return app


def _baseline():
    path = os.getenv("INFRAGRAM_OPERATION_DETAIL_BASELINE")
    if not path:
        return None
    spec = importlib.util.spec_from_file_location("_op_detail_baseline", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_real_read_model_and_latency(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires local disposable full PostgreSQL schema")
    if urlsplit(dsn).hostname not in {"127.0.0.1", "::1", "localhost"}:
        pytest.fail("disposable loopback PostgreSQL only")
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    auth = {"Authorization": f"Bearer {make_token(OWNER, SECRET)}"}
    outsider = {"Authorization": f"Bearer {make_token(FOREIGN, SECRET)}"}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        account_ids = []
        ops = []
        try:
            for owner, name in [(OWNER, "Own account"), (FOREIGN, "Foreign secret")]:
                account_ids.append(await pool.fetchval("""
                    INSERT INTO tg_accounts(owner_id,phone,first_name,is_active,session_str)
                    VALUES($1,$2,$3,true,'fixture-not-a-session') RETURNING id
                """, owner, f"synthetic-{owner}", name))
            own, foreign = account_ids
            when = datetime.now(UTC) - timedelta(minutes=5)
            op_id = await pool.fetchval("""
                INSERT INTO operation_queue(owner_id,op_type,status,params,
                        total_items,done_items,started_at,finished_at,last_error)
                VALUES($1,'mass_publish','cancelled',
                        jsonb_build_object('account_ids', ARRAY[$2::int,$3::int],
                                           'stopped_account_ids', ARRAY[$2::int]),
                        10,4,$4,$5,'synthetic status') RETURNING id
            """, OWNER, own, foreign, when, when + timedelta(seconds=20))
            ops.append(op_id)
            ops.append(await pool.fetchval("""
                INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items)
                VALUES($1,'mass_publish','pending',3,0) RETURNING id
            """, OWNER))
            await pool.executemany("""
                INSERT INTO operation_log(op_id,step_num,target,status,message,created_at,acc_id)
                VALUES($1,$2,$3,$4,$5,$6,$7)
            """, [(op_id, i, target, st, msg, when, aid) for i, (target, st, msg, aid) in enumerate([
                ("a", "error", "old failure", own),
                ("a", "ok", "retry succeeded", own),
                ("b", "fail", "target failed", own),
                ("nullable", None, "legacy status", None),
                ("blank", "", "blank legacy status", None),
                ("promote", "error", "service target", foreign),
                ("meta", "info", "latest journal marker", foreign),
            ])])
            await pool.execute("""
                INSERT INTO account_flood_log(account_id,operation_id,actual_wait)
                VALUES($1,$3,11),($2,$3,22)
            """, own, foreign, op_id)

            # Force the oldest-card path: the entire recent journal
            # window belongs to a different owner, whose text is never read
            # into the owner's response.
            foreign_op = await pool.fetchval("""
                INSERT INTO operation_queue(owner_id,op_type,status)
                VALUES($1,'mass_publish','running') RETURNING id
            """, FOREIGN)
            ops.append(foreign_op)
            await pool.execute("""
                INSERT INTO operation_log(op_id,step_num,target,status,message)
                SELECT $1,i,'foreign','info','foreign private journal' FROM generate_series(1,128) s(i)
            """, foreign_op)

            async def measure(module, expected_calls, pending_key):
                measured = MeasuredPool(pool, .035)
                async with TestClient(TestServer(_app(module, measured))) as client:
                    async def get(oid, headers):
                        async with client.get(f"/api/miniapp/operation/{oid}", headers=headers) as resp:
                            return resp.status, await resp.json()

                    assert (await get(op_id, {}))[0] == 401
                    assert not measured.queries
                    assert (await get(op_id, outsider))[0] == 404
                    assert len(measured.queries) == 1
                    assert (await get(op_id, auth))[0] == 200  # warm pool/statement caches
                    samples = []
                    for _ in range(5):
                        before = len(measured.queries)
                        start = time.monotonic()
                        status, body = await get(op_id, auth)
                        samples.append(time.monotonic() - start)
                        assert status == 200 and len(measured.queries)-before == expected_calls
                    status, no_log = await get(ops[1], auth)
                    assert status == 200 and "last_event" not in no_log
                    assert no_log["targets"]["seen"] == 0
                    assert body["lifecycle"] == "stopping"
                    assert body["stopped_account_ids"] == [own] and body["err_cnt"] == 1
                    assert body["accounts_impact"][0]["id"] == own and len(body["accounts_impact"]) == 1
                    assert [e["id"] for e in body["executors"]] == [own]
                    assert body["executors"][0]["stopped"] and body["last_event"]["message"] == "latest journal marker"
                    assert "Foreign secret" not in repr(body)
                    assert {s["key"]: s["n"] for s in body["targets"]["states"]} == {
                        "done": 1, "failed": 1, "other": 2, pending_key: 6,
                    }
                    body["last_event"].pop("age_s")
                    return body, no_log, median(samples)

            candidate, candidate_empty, candidate_p50 = await measure(mini_app_operations, 5, "stop_pending")
            baseline = _baseline()
            if baseline:
                old, old_empty, baseline_p50 = await measure(baseline, 7, "cancelled")
                # The old response called the unconfirmed remainder cancelled.
                # Compare the rest of the legacy/modern read models unchanged.
                pending = next(s for s in old["targets"]["states"] if s["key"] == "cancelled")
                pending.update(key="stop_pending", label="Остановка не подтверждена")
                assert (candidate, candidate_empty) == (old, old_empty)
                print(f"owner GET warmed, 35ms artificial RTT: baseline=7/{baseline_p50*1000:.1f}ms "
                      f"candidate=5/{candidate_p50*1000:.1f}ms")
            # Re-poll immediately after this operation enters the last
            # global window; the recent fast path must see new INFO too.
            await pool.execute("""
                INSERT INTO operation_log(op_id,step_num,target,status,message)
                VALUES($1,129,'meta','info','fresh own journal')
            """, op_id)
            async with TestClient(TestServer(_app(mini_app_operations, MeasuredPool(pool, 0)))) as client:
                async with client.get(f"/api/miniapp/operation/{op_id}", headers=auth) as resp:
                    assert resp.status == 200
                    fresh = await resp.json()
            assert fresh["last_event"]["message"] == "fresh own journal"
            assert fresh["targets"] == candidate["targets"]
            assert "foreign private journal" not in repr(fresh)
        finally:
            await pool.execute("DELETE FROM account_flood_log WHERE operation_id=ANY($1::bigint[])", ops)
            await pool.execute("DELETE FROM operation_queue WHERE id=ANY($1::int[])", ops)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", account_ids)
