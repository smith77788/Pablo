"""Search stored operation outcomes with real owner auth and disposable PostgreSQL."""
import argparse
import asyncio
import json
import os
from pathlib import Path
from statistics import median
import time

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import postgres

TOKEN = "1:synthetic-local-action-log"
ENDPOINT = "/api/miniapp/audit"


async def run(dsn, baseline):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN,
                      PYTHON_DOTENV_DISABLED="1", TG_API_ID="1", TG_API_HASH="fixture")
    from services.mini_app_api import setup_routes
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=2, max_size=6) as pool:
        await pool.execute("""
            CREATE TABLE operation_queue(id bigint PRIMARY KEY, owner_id bigint, label text, op_type text);
            CREATE TABLE operation_log(id bigint PRIMARY KEY, op_id bigint, step_num int, target text,
                                       status text, message text, created_at timestamptz);
            CREATE INDEX ON operation_log(op_id,created_at DESC,id DESC);
            INSERT INTO operation_queue VALUES(1,38,'Metadata batch','local_pool'),(2,39,'Private task','local_pool');
            INSERT INTO operation_log
            SELECT i,1,i,'Synthetic resource '||i,
                   CASE WHEN i=1 THEN 'error' WHEN i=2 THEN 'failed' ELSE 'done' END,
                   CASE WHEN i<=2 THEN 'Exact %_ cause' ELSE '' END, now()-interval '1 day'+i*interval '1 second'
            FROM generate_series(1,12000) i;
            INSERT INTO operation_log VALUES(12001,2,1,'Private resource','error','Exact %_ cause',now());
            ANALYZE;
        """)
        registered = web.Application()
        setup_routes(registered, pool)
        app = web.Application()
        app.router.add_get(ENDPOINT,next(r.handler for r in registered.router.routes()
                                         if r.method=="GET" and r.resource.canonical==ENDPOINT))
        async with TestClient(TestServer(app)) as client:
            async def get(uid=38, query=""):
                h={"Authorization":"Bearer "+make_token(uid,TOKEN)} if uid else {}
                async with client.get(ENDPOINT+query,headers=h) as r:
                    return r.status, await r.json()
            assert (await get(None))[0]==401
            q="?limit=50&verdict=failed&q=%25_"
            _, a = await get(query=q)
            assert a["page"]["total"] == (12000 if baseline else 2)
            if baseline:
                assert not any(x["status"] in ("error","failed") for x in a["entries"])
            else:
                assert [x["target"] for x in a["entries"]] == ["Synthetic resource 2","Synthetic resource 1"]
                assert (await get(query="?verdict=okay"))[0]==400
                for i,(status,result) in enumerate(await asyncio.gather(*(get(38+i%2,q) for i in range(16)))):
                    assert status==200 and result["page"]["total"] == (1 if i%2 else 2)
                    assert all(row["owner_id"]==38+i%2 for row in result["entries"])
                _, next_page=await get(query=q.replace("50","1")+"&offset=1")
                assert len(next_page["entries"])==1 and next_page["page"]["total"]==2
                assert not next_page["page"]["has_more"]
            times=[]
            for i in range(18):
                start=time.perf_counter()
                status,_=await get(query=q)
                assert status==200
                if i>=3: times.append((time.perf_counter()-start)*1000)
            print(json.dumps(dict(baseline=baseline, rows=12000, found=0 if baseline else 2, p50_ms=round(median(times),2))))


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin",type=Path,required=True)
    p.add_argument("--baseline",action="store_true")
    args=p.parse_args()
    with postgres(args.pg_bin.resolve()) as dsn:
        asyncio.run(run(dsn,args.baseline))
