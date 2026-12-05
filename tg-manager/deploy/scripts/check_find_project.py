"""Signed Mini App owned-project search on disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import time

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import percentile, postgres

OWNER, OTHER = 90038, 90039
TOKEN = "1:synthetic-local-project-search"
PATH = "/api/miniapp/search/everything"


async def run(dsn, baseline):
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from database.db import create_pool
    from services import mini_app_global_search, mini_app_networks
    from services.mini_app_auth import make_token

    pool = await create_pool()

    class Observed:
        calls = 0
        fail_projects = False

        async def fetch(self, sql, *args):
            self.calls += 1
            if self.fail_projects and "FROM network_instances" in sql:
                raise RuntimeError("fixture read unavailable")
            return await pool.fetch(sql, *args)

    fake = Observed()
    try:
        pid = await pool.fetchval("""INSERT INTO network_instances(owner_id,name,created_at)
            VALUES ($1,'Север_100%',now()-interval '1 day') RETURNING id""", OWNER)
        other_id = await pool.fetchval("INSERT INTO network_instances(owner_id,name) VALUES ($1,'Север_100%') RETURNING id", OTHER)
        await pool.execute("""
            INSERT INTO network_instances(owner_id,name)
            SELECT $1,'Север_100% '||g FROM generate_series(1,7) g;
        """, OWNER)
        await pool.execute("""
            INSERT INTO network_instances(owner_id,name)
            SELECT $1,'Ресурс '||g FROM generate_series(1,2000) g
        """, OWNER)
        await pool.execute("""
            INSERT INTO network_instances(owner_id,name)
            SELECT $1,'Север_100% '||g FROM generate_series(1,10000) g
        """, OTHER)
        await pool.execute("""
            INSERT INTO network_instances(owner_id,name)
            SELECT $1,'ТочныйПредел '||g FROM generate_series(1,6) g
        """, OWNER)
        await pool.execute(
            "INSERT INTO operation_queue(owner_id,op_type,status,params,label,total_items) "
            "VALUES($1,'check','done','{}','Север_100%',1)", OWNER)
        await pool.execute("ANALYZE network_instances; ANALYZE operation_queue")
        app = web.Application()
        mini_app_global_search.setup_routes(app, fake)
        mini_app_networks.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            def auth(owner):
                return {"Authorization": "Bearer " + make_token(owner, TOKEN)}

            async def request(owner=OWNER, query="Север_100%", per=6):
                start = time.perf_counter_ns()
                async with client.get(PATH, params={"q": query, "per": str(per)}, headers=auth(owner)) as response:
                    assert response.status == 200
                    return await response.json(), (time.perf_counter_ns() - start) / 1e6

            def projects(result):
                return next((g["items"] for g in result["groups"] if g["key"] == "projects"), [])

            async with client.get(PATH, params={"q": "север"}) as response:
                assert response.status == 401
            result, _ = await request()
            hits = projects(result)
            assert any(g["key"] == "operations" for g in result["groups"])
            if baseline:
                assert not hits
            else:
                assert hits[0] == {"title": "Север_100%", "subtitle": "", "fn": "openNetworkBuilder", "arg": pid}
                assert len(hits) == 6 and result["capped"]
                detail = f"/api/miniapp/networks/{hits[0]['arg']}"
                async with client.get(detail, headers=auth(OWNER)) as response:
                    assert response.status == 200 and (await response.json())["id"] == pid
                async with client.get(detail, headers=auth(OTHER)) as response:
                    assert response.status == 404
                expanded, _ = await request(per=25)
                assert len(projects(expanded)) == 8 and not expanded["capped"]
                exact, _ = await request(query="ТочныйПредел")
                assert len(projects(exact)) == 6 and not exact["capped"]
                wrong, _ = await request(query="Север%100_")
                assert not projects(wrong)
            for _ in range(5):
                await request()
            fake.calls = 0
            samples = [(await request())[1] for _ in range(30)]
            per_request = fake.calls / len(samples)
            ids = [OWNER, OTHER] * 8
            parallel = await asyncio.gather(*(request(owner) for owner in ids))
            for owner, (res, _) in zip(ids, parallel):
                found = projects(res)
                if baseline:
                    assert not found
                else:
                    assert found[0]["arg"] == (pid if owner == OWNER else other_id)
                    assert all(item["arg"] != (other_id if owner == OWNER else pid) for item in found)
            if not baseline:
                fake.fail_projects = True
                degraded, _ = await request()
                assert degraded["failed"] == ["Проекты"] and degraded["found"] == 1
                fake.fail_projects = False
                restored, _ = await request()
                assert projects(restored)[0]["arg"] == pid
            print(json.dumps({"project_hits": len(hits), "queries_per_request": per_request,
                              "p95_ms": round(percentile(samples, .95), 2), "signed_parallel": len(ids)}))
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin) as dsn:
        asyncio.run(run(dsn, args.baseline))
