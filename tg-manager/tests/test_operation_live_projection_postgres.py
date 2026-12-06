"""One signed live read, same progress evidence and no full-card payload."""
import asyncio
from datetime import UTC, datetime, timedelta
import os
from statistics import median
from time import monotonic
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import asyncpg
import pytest

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token


@pytest.mark.asyncio
async def test_live_card_projection_is_owned_and_exact(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("full disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    key, owner = "synthetic-live-projection", 97112331
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    auth = {"Authorization": "Bearer " + make_token(owner, key)}
    foreign = {"Authorization": "Bearer " + make_token(owner + 1, key)}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        account = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,first_name,is_active,session_str)
            VALUES($1,'synthetic-live-projection','fixture-account',TRUE,'no-real-session') RETURNING id
        """,owner)
        op_ids = []
        class Meter:
            calls = 0
            delay = 0
            fail = False

            async def _read(self, fn, sql, *args, **kwargs):
                self.calls += 1
                if self.fail:
                    raise asyncpg.PostgresConnectionError("synthetic private driver detail")
                if self.delay:
                    await asyncio.sleep(self.delay)
                return await fn(sql, *args, **kwargs)

            async def fetchrow(self, sql, *args, **kw):
                return await self._read(pool.fetchrow, sql, *args, **kw)

            async def fetch(self, sql, *args, **kw):
                return await self._read(pool.fetch, sql, *args, **kw)

            async def fetchval(self, sql, *args, **kw):
                return await self._read(pool.fetchval, sql, *args, **kw)

        try:
            start = datetime.now(UTC) - timedelta(minutes=5)
            for status in ("running", "cancelled", "done"):
                op_ids.append(await pool.fetchval("""
                    INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items,
                        created_at,started_at,finished_at,params,result)
                    VALUES($1,'check_accounts_health',$2,4,2,$3::timestamptz,$3::timestamptz+interval '1 minute',
                        CASE WHEN $2='running' THEN NULL ELSE $3::timestamptz+interval '2 minutes' END,
                        jsonb_build_object('account_ids', jsonb_build_array($4::int)),
                        CASE WHEN $2='cancelled' THEN NULL ELSE
                         jsonb_build_object('summary',repeat('result omitted from live poll ',500)) END)
                    RETURNING id
                """,owner,status,start,account))
            for op in op_ids[:2]:
                await pool.execute("""
                    INSERT INTO operation_log(op_id,step_num,target,status,message,acc_id)
                    VALUES($1,1,'first','ok','first fixture',$2),
                          ($1,2,'second','skipped','latest fixture',$2)
                """,op,account)
            meter = Meter()
            app = web.Application()
            mini_app_operations.setup_routes(app,meter)
            async with TestClient(TestServer(app)) as client:
                async def fetch(oid, headers=auth, live=True):
                    path = f"/api/miniapp/operation/{oid}" + ("?view=live" if live else "")
                    before = meter.calls
                    async with client.get(path, headers=headers) as resp:
                        raw = await resp.read()
                        return resp.status, await resp.json(), len(raw), meter.calls-before, resp.headers

                assert (await fetch(op_ids[0], headers={}))[0:4:3] == (401,0)
                outside = await fetch(op_ids[0],headers=foreign)
                missing = await fetch(987654321)
                assert outside[:2] == missing[:2] and missing[0]==404 and outside[3]==1
                meter.fail=True
                failed=await fetch(op_ids[0])
                assert failed[0]==503 and "private driver" not in str(failed[1])
                meter.fail=False
                for oid in op_ids:
                    narrow, full = await fetch(oid), await fetch(oid,live=False)
                    assert narrow[0]==full[0]==200 and narrow[3]==1
                    assert narrow[4]["Cache-Control"] == "no-store"
                    assert set(narrow[1]) <= {"id","operation_id","lifecycle","status","total_items",
                        "done_items","created_at","started_at","finished_at","scheduled_for",
                        "targets","last_event","stall_min"}
                    n, f = narrow[1], full[1]
                    for field in n.keys() - {"last_event"}:
                        assert n[field] == f[field], field
                    if "last_event" in n:
                        assert {k:v for k,v in n["last_event"].items() if k!="age_s"} == {
                            k:v for k,v in f["last_event"].items() if k!="age_s"}
                    assert narrow[2] < full[2]
                if os.getenv("INFRAGRAM_LIVE_READ_BENCH"):
                    for extra in (0.0,0.02):
                        meter.delay=extra
                        samples={False:[],True:[]}
                        for i in range(10):
                            for live in ((False,True) if i%2==0 else (True,False)):
                                at=monotonic()
                                status,_,size,count,_=await fetch(op_ids[0],live=live)
                                assert status==200
                                samples[live].append(((monotonic()-at)*1000,size,count))
                        print("OP_LIVE_POLL_MEASURED",extra,[
                            tuple(round(median(x),2) for x in zip(*samples[l])) for l in (False,True)])
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=ANY($1::int[])",op_ids)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1",account)
