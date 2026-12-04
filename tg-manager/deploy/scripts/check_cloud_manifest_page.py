"""Synthetic signed cloud-list HTTP benchmark on an isolated PostgreSQL."""
import argparse
import asyncio
import json
import os
from pathlib import Path
from time import perf_counter

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import percentile, postgres

TOKEN = "1:synthetic-cloud-manifest"


class Observed:
    def __init__(self, pool):
        self.pool = pool
        self.calls = 0

    async def fetch(self, *a, **kw):
        self.calls += 1
        return await self.pool.fetch(*a, **kw)

    async def fetchrow(self, *a, **kw):
        self.calls += 1
        return await self.pool.fetchrow(*a, **kw)

    async def fetchval(self, *a, **kw):
        self.calls += 1
        return await self.pool.fetchval(*a, **kw)


async def exercise(dsn, baseline):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN, PYTHON_DOTENV_DISABLED="1")
    from services import mini_app_cloud
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=2, max_size=8) as pool:
        for name in ("schema_v212_tg_cloud.sql", "schema_v213_tg_cloud_replicas.sql"):
            await pool.execute(Path(name).read_text())
        await pool.execute("""
            INSERT INTO tg_cloud_files(owner_id,name,chunk_count,status)
            SELECT u, u||'/'||i, 2, 'stored'
              FROM generate_series(11,12) u CROSS JOIN generate_series(1,620) i;
            INSERT INTO tg_cloud_chunks(file_id,owner_id,ord,status)
            SELECT f.id,f.owner_id,n,'stored'
              FROM tg_cloud_files f CROSS JOIN generate_series(0,1) n;
            INSERT INTO tg_cloud_chunk_locs(chunk_id,owner_id,replica,locator,status)
            SELECT c.id,c.owner_id,n,c.id||'/'||n,
                   CASE WHEN n<(c.file_id%4) THEN 'stored' ELSE 'dead' END
              FROM tg_cloud_chunks c CROSS JOIN generate_series(0,2) n;
        """)
        observed = Observed(pool)
        app = web.Application()
        mini_app_cloud.setup_routes(app, observed)
        async with TestClient(TestServer(app)) as client:
            async def page(uid, offset=0):
                start = perf_counter()
                async with client.get("/api/miniapp/cloud/files", params={"limit":500,"offset":offset},
                                      headers={"Authorization":"Bearer "+make_token(uid,TOKEN)}) as response:
                    assert response.status == 200
                    data = await response.json()
                return data, (perf_counter()-start)*1000

            first, _ = await page(11)
            q = observed.calls
            assert q == (502 if baseline else 2), q
            tail, _ = await page(11,500)
            empty, _ = await page(11,620)
            assert first["total"] == tail["total"] == empty["total"] == 620
            assert [len(d["files"]) for d in (first,tail,empty)] == [500,120,0]
            ids = [f["id"] for d in (first,tail) for f in d["files"]]
            assert len(set(ids)) == 620 and ids == sorted(ids, reverse=True)
            assert {f["min_replicas"] for f in first["files"]} == {0,1,2,3}
            assert all(f["min_replicas"] == f["id"]%4 for f in first["files"])
            samples = [(await page(11))[1] for _ in range(16)]
            before_burst = observed.calls
            bursts = await asyncio.gather(*(page(u) for u in [11,12]*4))
            assert observed.calls-before_burst == q*len(bursts)
            for uid,(data,_) in zip([11,12]*4,bursts,strict=True):
                assert all(f["name"].startswith(f"{uid}/") for f in data["files"])
            await pool.execute("ALTER TABLE tg_cloud_chunk_locs RENAME TO fixture_cloud_locs_unavailable")
            bad_health, _ = await page(12)
            assert len(bad_health["files"]) == 500 and bad_health["total"] == 620
            assert all(f["min_replicas"] is None for f in bad_health["files"])
            print(json.dumps({"baseline":baseline,"list_rows":500,"queries":q,
                              "p95_ms":round(percentile(samples,.95),2),
                              "burst_8_p95_ms":round(percentile([ms for _,ms in bursts],.95),2)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin",type=Path,required=True)
    parser.add_argument("--baseline",action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin) as dsn:
        asyncio.run(exercise(dsn,args.baseline))
