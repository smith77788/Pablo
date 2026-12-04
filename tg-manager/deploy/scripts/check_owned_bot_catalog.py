"""Find a late owned bot over signed HTTP on disposable PostgreSQL only."""
import argparse
import asyncio
import os
from pathlib import Path
from time import perf_counter

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import percentile, postgres

TOKEN = "1:synthetic-bot-catalog-read"


async def exercise(dsn):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN, PYTHON_DOTENV_DISABLED="1")
    from services import mini_app_find
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=2, max_size=6) as pool:
        await pool.execute("""
            CREATE TABLE managed_bots(id serial,bot_id bigint,added_by bigint,username text,extra_username text,
                first_name text,is_active boolean,deleted_at timestamptz,token text);
            INSERT INTO managed_bots(bot_id,added_by,username,first_name,is_active,token)
            SELECT i,301,'basic_'||i,'Runner '||i,i%2=0,'not-returned'
            FROM generate_series(1,1600) i;
            INSERT INTO managed_bots(bot_id,added_by,username,extra_username,first_name,is_active,deleted_at,token)
            VALUES (9007199254741001,301,'remote_bot','press_archived','Archive [%_] bot',false,NULL,'bogus-token1'),
                   (9007199254741002,302,'remote_bot2','press_archived','Not mine',true,NULL,'bogus-token2'),
                   (9007199254741003,301,'erased','press_archived','Deleted',true,now(),'bogus-token3');
            CREATE INDEX ON managed_bots(added_by);
            ANALYZE;
        """)
        app = web.Application()
        mini_app_find.setup_routes(app,pool)
        async with TestClient(TestServer(app)) as c:
            async def get(q,uid=301,code=200,**kw):
                headers = {"Authorization":"Bearer "+make_token(uid,TOKEN)} if uid else {}
                async with c.get("/api/miniapp/find", params={"q":q,"scope":"own_bots",**kw},headers=headers) as r:
                    assert r.status==code,(r.status,await r.text())
                    return await r.json()
            await get("press_archived",uid=None,code=401)
            one=await get("@PRESS_ARCHIVED",exact="1")
            assert [r["id"] for r in one["items"]]==["9007199254741001"]
            assert one["items"][0]["is_active"] is False and "token" not in one["items"][0]
            assert (await get("press_archived",uid=302,exact="1"))["items"][0]["id"]=="9007199254741002"
            assert (await get("[%_]"))["page"]["total"]==1
            assert (await get("#9007199254741001",state="enabled"))["page"]["total"]==0
            assert (await get("#9007199254741001",state="paused"))["page"]["total"]==1
            assert (await get("Runner",state="paused"))["page"]["total"]==800
            await get("Runner",state="unknown",code=400)
            pages=[await get("Runner",offset=str(i)) for i in (0,30,1590,1620)]
            assert [len(p["items"]) for p in pages]==[30,30,10,0]
            assert all(p["page"]["total"]==1600 for p in pages)
            assert len({r["id"] for p in pages for r in p["items"]})==70
            await pool.execute("""INSERT INTO managed_bots(bot_id,added_by,extra_username,username,is_active)
                                   VALUES(9007199254741099,301,'press_archived','second_alias',true)""")
            assert (await get("press_archived",exact="1"))["page"]["total"]==2
            await pool.execute("DROP TABLE managed_bots")
            await get("Runner",code=503)
    print("Owned alias and ID exact, 1,600 search hits, 30/30/10, paused filter, no token, no outage-as-empty")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin", type=Path, required=True)
    with postgres(p.parse_args().pg_bin.resolve()) as dsn:
        asyncio.run(exercise(dsn))
