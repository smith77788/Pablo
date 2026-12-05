"""Two tabs editing one owner's post template on disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import postgres

TOKEN = "1:synthetic-local-post-template"


class ObservedPool:
    def __init__(self, pool):
        self.pool, self.fail = pool, False

    async def fetch(self, *a):
        if self.fail:
            raise RuntimeError("synthetic database read failure")
        return await self.pool.fetch(*a)

    async def fetchrow(self, *a):
        return await self.pool.fetchrow(*a)

    async def fetchval(self, *a):
        if self.fail:
            raise RuntimeError("synthetic database count failure")
        return await self.pool.fetchval(*a)


async def run(dsn, baseline):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN,
                      PYTHON_DOTENV_DISABLED="1", TG_API_ID="1", TG_API_HASH="fixture")
    from services.mini_app_auth import make_token
    from services.mini_app_broadcast import setup_routes

    async with asyncpg.create_pool(dsn,min_size=2,max_size=4) as db:
        await db.execute("""
            CREATE TABLE asset_templates(
                id bigserial PRIMARY KEY, owner_id bigint, asset_type text, name text,
                template jsonb NOT NULL, created_at timestamptz DEFAULT NOW()
            );
            INSERT INTO asset_templates(owner_id,asset_type,name,template)
            VALUES (38,'post','Test','{"text":"A","buttons":[{"t":"keep"}]}'),
                   (39,'post','Foreign','{"text":"other"}');
        """)
        p=ObservedPool(db)
        app=web.Application()
        setup_routes(app,p)
        async with TestClient(TestServer(app)) as client:
            def auth(uid):
                return {"Authorization":"Bearer "+make_token(uid,TOKEN)}

            async def get(suffix=""):
                async with client.get("/api/miniapp/templates"+suffix,headers=auth(38)) as r:
                    return r.status,await r.json()

            async def save(text, revision, uid=38):
                data={"name":"Test","text":text,"expected_revision":revision}
                async with client.put("/api/miniapp/template/1",headers=auth(uid),json=data) as r:
                    return r.status,await r.json()

            assert (await get())[0]==200
            first=(await get())[1]["templates"][0]
            v=first.get("revision","a"*32)
            assert (await save("Other",v,39))[0]==404
            replies=await asyncio.gather(save("Draft B",v),save("Draft C",v))
            assert sorted(r[0] for r in replies)==([200,200] if baseline else [200,409])
            current=await db.fetchrow("SELECT template->>'text' AS text,xmin::text FROM asset_templates WHERE id=1")
            assert current["text"] in ["Draft B","Draft C"]
            assert (await save(current["text"],v))[0]==200
            after=await db.fetchval("SELECT xmin::text FROM asset_templates WHERE id=1")
            assert (after==current["xmin"]) is not baseline
            assert await db.fetchval("SELECT template->'buttons' FROM asset_templates WHERE id=1")=='[{"t": "keep"}]'
            p.fail=True
            status,failed=await get()
            assert status==(200 if baseline else 503)
            assert ("templates" in failed) is baseline
            p.fail=False
            _, past=await get("?offset=10")
            assert past["total"]==1 and not past["templates"]
            print(dict(baseline=baseline,save_statuses=sorted(r[0] for r in replies),
                       repeated_writes=1 if baseline else 0,storage_failure=status))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin",type=Path,required=True)
    p.add_argument("--baseline",action="store_true")
    args=p.parse_args()
    with postgres(args.pg_bin.resolve()) as dsn:
        asyncio.run(run(dsn,args.baseline))
