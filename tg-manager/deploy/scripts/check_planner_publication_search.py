"""Read-only publication search against local PostgreSQL and signed HTTP."""
import argparse
import asyncio
import os
from pathlib import Path
from time import perf_counter

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, percentile, postgres

TOKEN="1:synthetic-local-publication-search"
API="/api/miniapp/planner"


async def run(dsn, baseline):
    os.environ.update(DATABASE_URL=dsn,MANAGER_BOT_TOKEN=TOKEN,BOT_TOKEN=TOKEN,PYTHON_DOTENV_DISABLED="1")
    from services import mini_app_planner
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn,min_size=2,max_size=8) as pool:
        for name in ("schema.sql","schema_v2.sql","schema_v27.sql"):
            await pool.execute((ROOT/name).read_text())
        await pool.execute("""
            ALTER TABLE managed_bots ADD COLUMN deleted_at timestamptz;
            ALTER TABLE operation_queue ALTER COLUMN id TYPE bigint, ADD COLUMN label text, ADD COLUMN scheduled_for timestamptz,
              ADD COLUMN last_error text;
            ALTER TABLE scheduled_broadcasts ADD COLUMN repeat_interval_min int, ADD COLUMN broadcast_id bigint;
            INSERT INTO operation_queue(owner_id,op_type,status,label,scheduled_for,params)
            SELECT 301,'mass_publish','scheduled','Обычный выпуск '||n,now()+n*interval '1 minute','{}'
            FROM generate_series(1,840) n;
            INSERT INTO operation_queue(owner_id,op_type,status,label,scheduled_for,finished_at,params)
            SELECT 301,'quick_post','done','История '||n,now()-n*interval '1 minute',now()-n*interval '1 minute','{}'
            FROM generate_series(1,6800) n;
            INSERT INTO operation_queue(id,owner_id,op_type,status,label,scheduled_for,finished_at,params)
            VALUES (9007199254741001,301,'mass_publish','scheduled','Дальний выпуск',now()+interval '10 days',NULL,
                    '{"text":"Launch [%_] marker"}'),
                   (9007199254741002,301,'quick_post','done','Старый выпуск',now()-interval '10 days',now()-interval '10 days',
                    '{"message_text":"Launch [%_] + note"}'),
                   (9007199254741003,302,'quick_post','done','Другой владелец',now()-interval '2 days',now()-interval '2 days',
                    '{"text":"Launch [%_] marker"}'),
                   (9007199254741004,301,'check_accounts_health','scheduled','Не публикация',now(),NULL,
                    '{"text":"Launch [%_] marker"}'),
                   (9007199254741005,301,'quick_post','pending','Некорректный повтор',NULL,NULL,
                    '{"repeat_interval_min":"unsupported","text":"Launch [%_] marker"}'),
                   (9007199254741006,301,'quick_post','done','Вне истории',now()-interval '16 days',now()-interval '16 days',
                    '{"text":"Launch [%_] marker"}');
            INSERT INTO operation_queue(owner_id,op_type,status,label,scheduled_for,finished_at)
            SELECT 301,'quick_post','failed','PRESS-ALPHA-'||n,now()-interval '6 days',now()-interval '6 days'
            FROM generate_series(1,74) n;
            ANALYZE;
        """)
        app=web.Application()
        mini_app_planner.setup_routes(app,pool)
        async with TestClient(TestServer(app)) as c:
            async def get(q=None,scope="upcoming",offset=0,uid=301,code=200):
                auth={"Authorization":"Bearer "+make_token(uid,TOKEN)} if uid else {}
                params={} if q is None else {"content_q":q,"scope":scope,"offset":str(offset)}
                async with c.get(API,headers=auth,params=params) as res:
                    assert res.status==code,(res.status,await res.text())
                    return await res.json()
            await get("[%_]",uid=None,code=401)
            normal=await get()
            assert not ({9007199254741001,9007199254741002}&
                        {row["id"] for row in normal["upcoming"]+normal["history"]})
            if baseline:
                out=await get("[%_]")
                assert "items" not in out and len(out["history"])==30
                print("base: 0/2 distant publications; no server search")
                return

            assert (await get("LAUNCH [%_]"))["items"][0]["id"]=="9007199254741001"
            assert [r["id"] for r in (await get("[%_]","history"))["items"]]==["9007199254741002"]
            assert [r["id"] for r in (await get("[%_]","history",uid=302))["items"]]==["9007199254741003"]
            assert (await get("#9007199254741001"))["page"]["total"]==1
            await get("x",code=400)
            await get("valid",scope="all",code=400)
            pages=await asyncio.gather(*(get("press-alpha","history",offset=i) for i in (0,30,60,90)))
            assert [len(d["items"]) for d in pages]==[30,30,14,0]
            assert all(d["page"]["total"]==74 for d in pages)
            ids=[r["id"] for d in pages for r in d["items"]]
            assert len(set(ids))==74
            times=[]
            for _ in range(24):
                t=perf_counter()
                await get("press-alpha","history")
                times.append((perf_counter()-t)*1000)
            print(f"candidate: 2/2 distant publications, 74 hits over 30+30+14, p95 {percentile(times,.95):.2f} ms; exact owner and ID, 24 reads")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin",required=True,type=Path)
    parser.add_argument("--baseline",action="store_true")
    args=parser.parse_args()
    with postgres(args.pg_bin.resolve()) as dsn:
        asyncio.run(run(dsn,args.baseline))
