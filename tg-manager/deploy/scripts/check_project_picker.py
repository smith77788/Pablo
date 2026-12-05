"""Read and attach project catalog resources on a signed disposable PG fixture."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import postgres

TOKEN = "1:synthetic-local-project-picker"
BASE = "/api/miniapp/networks/1"
C = BASE+"/catalog"


async def run(dsn, baseline):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN,
                      PYTHON_DOTENV_DISABLED="1", TG_API_ID="1", TG_API_HASH="fixture",
                      INFRAGRAM_PROJECT_PILOT_IDS="38,39")
    from services.mini_app_auth import make_token
    from services.mini_app_networks import setup_routes

    async with asyncpg.create_pool(dsn,min_size=2,max_size=6) as pool:
        await pool.execute("""
            CREATE TABLE network_instances(id int PRIMARY KEY, owner_id bigint);
            CREATE TABLE network_nodes(id serial PRIMARY KEY,instance_id int,node_type text,ref_id bigint,label text);
            CREATE INDEX ON network_nodes(instance_id);
            CREATE TABLE managed_channels(channel_id bigint,owner_id bigint,title text,username text,
                                          type text,PRIMARY KEY(owner_id,channel_id));
            CREATE TABLE operation_audit(owner_id bigint,action text,target text,result text,
                                         error_msg text,operation_id bigint);
            INSERT INTO network_instances VALUES(1,38),(2,38),(3,39);
            INSERT INTO managed_channels
              SELECT 9007199254750000+i,38,'Channel '||i,'pick_'||i,'channel'
              FROM generate_series(1,83) i;
            INSERT INTO managed_channels
              VALUES(9007199254750090,39,'Foreign','private','channel'),
                    (9007199254750100,38,'Group','grp','group');
            INSERT INTO network_nodes(instance_id,node_type,ref_id)
              SELECT 1,'channel',9007199254750000+i FROM generate_series(1,47) i;
            INSERT INTO network_nodes(instance_id,node_type,ref_id)
              VALUES(1,'chat',9007199254750100),(2,'channel',9007199254750083);
            ANALYZE;
        """)
        app = web.Application()
        setup_routes(app,pool)
        async with TestClient(TestServer(app)) as client:
            async def read(query, uid=38):
                h={"Authorization":"Bearer "+make_token(uid,TOKEN)} if uid else {}
                async with client.get(C+query,headers=h) as r:
                    return r.status,await r.json()
            q="?type=channel&unlinked=1"
            assert (await read(q,None))[0]==401
            assert (await read(q,39))[0]==404
            _, first=await read(q)
            assert len(first["items"])==30
            if baseline:
                assert first["items"][0]["id"]=="9007199254750001"
                assert (await read(q+"&offset=30"))[1]==first
                print("baseline: 30 listed, 0 eligible for a new link, offset ignored")
            else:
                assert first["page"]["total"]==36 and first["has_more"]
                assert first["items"][0]["id"]=="9007199254750048"
                _, last=await read(q+"&offset=30")
                assert last["page"]["shown"]==6 and not last["has_more"]
                assert last["items"][-1]["id"]=="9007199254750083"
                assert len({row["id"] for row in first["items"]+last["items"]})==36
                assert (await read(q+"&q=%40pick_83"))[1]["page"]["total"]==1
                assert (await read(q+"&q=Foreign"))[1]["page"]["total"]==0
                assert (await read("?type=group&unlinked=1"))[1]["page"]["total"]==0
                assert (await read(q+"&offset=100"))[1]["page"]["total"]==36
                headers={"Authorization":"Bearer "+make_token(38,TOKEN)}
                payload={"type":"channel","object_id":"9007199254750083","label":"local"}
                async with client.post(BASE+"/nodes",headers=headers,json=payload) as r:
                    assert r.status==200,await r.text()
                    assert (await r.json())["ok"]
                assert (await read(q))[1]["page"]["total"]==35
                assert (await read(q+"&q=%40pick_83"))[1]["page"]["total"]==0
                assert await pool.fetchval("SELECT count(*) FROM network_nodes WHERE ref_id=$1",9007199254750083)==2
                print("candidate: all 36 eligible, pages 30+6, exact link; other project untouched")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin",type=Path,required=True)
    p.add_argument("--baseline",action="store_true")
    args=p.parse_args()
    with postgres(args.pg_bin.resolve()) as dsn:
        asyncio.run(run(dsn,args.baseline))
