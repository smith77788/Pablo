"""Read a signed project card while its own topology changes on disposable PG."""
from __future__ import annotations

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

TOKEN = "1:synthetic-local-project-snapshot"
PATH = "/api/miniapp/networks/1"


class Observe:
    def __init__(self, pool):
        self.pool, self.calls, self.fail = pool, 0, False
        self.phase = self.resume = None

    async def query(self, method, sql, args):
        self.calls += 1
        if self.fail:
            raise RuntimeError("disposable database fixture unavailable")
        result = await method(sql, *args)
        if self.phase is not None and ("FROM network_nodes WHERE instance_id" in sql or
                                       "WITH project AS MATERIALIZED" in sql):
            phase, resume = self.phase, self.resume
            self.phase = None
            phase.set()
            await resume.wait()
        return result

    async def fetchrow(self, sql, *args):
        return await self.query(self.pool.fetchrow, sql, args)

    async def fetch(self, sql, *args):
        return await self.query(self.pool.fetch, sql, args)


async def run(dsn, baseline):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN,
                      PYTHON_DOTENV_DISABLED="1", TG_API_ID="1", TG_API_HASH="fixture")
    from services.mini_app_auth import make_token
    from services.mini_app_networks import setup_routes

    async with asyncpg.create_pool(dsn, min_size=2, max_size=8) as db:
        await db.execute("""
            CREATE TABLE network_instances(id integer PRIMARY KEY,owner_id bigint,name text,status text,description text);
            CREATE TABLE network_nodes(id integer PRIMARY KEY,instance_id integer,node_type text,
                                       ref_id bigint,label text,created_at timestamptz DEFAULT now());
            CREATE INDEX ON network_nodes(instance_id);
            CREATE TABLE network_edges(id integer PRIMARY KEY,instance_id integer,source_node_id integer,
                                       target_node_id integer,edge_type text);
            CREATE INDEX ON network_edges(instance_id);
            CREATE TABLE tg_accounts(id integer PRIMARY KEY,owner_id bigint,first_name text,username text);
            CREATE TABLE managed_bots(bot_id bigint PRIMARY KEY,added_by bigint,first_name text,username text,deleted_at timestamptz);
            CREATE TABLE managed_channels(channel_id bigint,owner_id bigint,title text,username text,
                                          type text, PRIMARY KEY(owner_id,channel_id));
            CREATE TABLE operation_audit(id bigint PRIMARY KEY,owner_id bigint,action text,target text,
                                         result text,operation_id bigint,occurred_at timestamptz DEFAULT now());
            CREATE INDEX ON operation_audit(owner_id,occurred_at DESC);
            INSERT INTO network_instances VALUES(1,38,'Own project','active',NULL),(2,39,'Private neighbor','active',NULL);
            INSERT INTO tg_accounts SELECT i,38,'Account '||i,'' FROM generate_series(1,150) i;
            INSERT INTO managed_bots SELECT i,38,'Bot '||i,'',NULL FROM generate_series(1,150) i;
            INSERT INTO managed_channels SELECT (-9007199254742000-i),38,'Channel '||i,'',
                   CASE WHEN i<=150 THEN 'channel' ELSE 'group' END FROM generate_series(1,300) i;
            INSERT INTO network_nodes
              SELECT i,1,CASE WHEN i<=150 THEN 'account' WHEN i<=300 THEN 'bot'
                            WHEN i<=450 THEN 'channel' ELSE 'chat' END,
                     CASE WHEN i<=150 THEN i WHEN i<=300 THEN i-150 ELSE -9007199254742000-(i-300) END,
                     'Node '||i FROM generate_series(1,600) i;
            INSERT INTO network_edges
              SELECT i,1,i,i+1,'admin' FROM generate_series(1,599) i;
            INSERT INTO network_nodes VALUES(700,2,'account',NULL,'Private node',now());
            INSERT INTO network_edges VALUES(900,1,1,700,'legacy orphan');
            UPDATE managed_bots SET added_by=39 WHERE bot_id=100;
            ANALYZE;
        """)
        p = Observe(db)
        app = web.Application()
        setup_routes(app, p)
        async with TestClient(TestServer(app)) as client:
            async def get(uid=38):
                headers={"Authorization":"Bearer "+make_token(uid,TOKEN)} if uid else {}
                async with client.get(PATH,headers=headers) as r:
                    return r.status,await r.json(),r.headers.get("Cache-Control")

            assert (await get(None))[0]==401 and (await get(39))[0]==404
            before=p.calls
            status, d, cache=await get()
            queries=p.calls-before
            assert status==200 and queries==(8 if baseline else 1)
            assert len(d["nodes"])==600 and len(d["edges"])==(600 if baseline else 599)
            assert d["nodes"][249]["resource_available"] is False or baseline
            assert "-9007199254742001" in [n["object_id_text"] for n in d["nodes"]]
            if not baseline:
                assert d["unresolved_edges"]==1 and cache=="private, no-store"
                assert len([n for n in d["nodes"] if n.get("resource_available")])==599
                assert "Private node" not in str(d)
            p.fail=True
            assert (await get())[0]==(404 if baseline else 503)
            p.fail=False

            runs=[]
            for i in range(18):
                start=time.perf_counter()
                assert (await get())[0]==200
                if i>=3: runs.append((time.perf_counter()-start)*1000)
            phase=asyncio.Event()
            p.phase,p.resume=phase,asyncio.Event()
            task=asyncio.create_task(get())
            try:
                await asyncio.wait_for(phase.wait(),timeout=5)
                async with db.acquire() as conn, conn.transaction():
                    await conn.execute("DELETE FROM network_edges WHERE id=599")
                    await conn.execute("DELETE FROM network_nodes WHERE id=600")
                    await conn.execute("""INSERT INTO operation_audit(id,owner_id,action,target,result)
                       VALUES(1,38,'project_node_detach','project:1 node:600','success')""")
            finally:
                p.resume.set()
            code,during,_=await asyncio.wait_for(task,timeout=5)
            assert code==200 and len(during["nodes"])==600
            assert bool(during["topology_history"]) is baseline
            assert any(e["id"]==599 for e in during["edges"]) is not baseline
            _,after,_=await get()
            assert len(after["nodes"])==599 and after["topology_history"][0]["target"]=="project:1 node:600"
            print(json.dumps(dict(baseline=baseline,nodes=600,queries=queries,p50_ms=round(median(runs),2),
                                  slowest_ms=round(max(runs),2),mixed_snapshot=baseline)))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin",type=Path,required=True)
    p.add_argument("--baseline",action="store_true")
    args=p.parse_args()
    with postgres(args.pg_bin.resolve()) as dsn:
        asyncio.run(run(dsn,args.baseline))
