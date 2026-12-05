"""Verify the signed webhook journal on disposable PostgreSQL; no deliveries are sent."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
from time import perf_counter

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, percentile, postgres

OWNER, OTHER = 301, 302
TOKEN = "1:synthetic-journal"


async def run(dsn: str, baseline: bool) -> None:
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import mini_app_integrations
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        for name in ("schema.sql", "schema_v2.sql", "schema_v15.sql", "schema_v26.sql", "schema_v27.sql", "schema_v40.sql", "schema_v111.sql", "schema_v262_integrations.sql"):
            await pool.execute((ROOT / name).read_text())
        await pool.execute("""
            INSERT INTO webhook_endpoints(id,owner_id,kind,name,url)
            VALUES (701,301,'http','Own','https://own.invalid'),
                   (702,302,'http','Other','https://other.invalid'),
                   (703,301,'http','Empty','https://empty.invalid');
            INSERT INTO integration_events(owner_id,event)
            SELECT CASE WHEN n=5014 THEN 302 ELSE 301 END,'webhook.test'
            FROM generate_series(1,5014) AS n;
            INSERT INTO webhook_deliveries(endpoint_id,event_id,owner_id,event,status,created_at)
            SELECT CASE WHEN id=5014 THEN 702 ELSE 701 END,id,owner_id,event,
                   CASE WHEN id=1 THEN 'skipped' WHEN id<=13 OR id=5014 THEN 'failed'
                        WHEN id=14 THEN 'pending' ELSE 'delivered' END,
                   now() - CASE WHEN id<=14 THEN interval '1 hour' ELSE interval '0' END
            FROM integration_events ORDER BY id;
        """)
        app = web.Application()
        mini_app_integrations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def get(endpoint=701, owner=OWNER, failed=False, status=200):
                headers = {"Authorization": "Bearer " + make_token(owner, TOKEN)} if owner else {}
                async with client.get(f"/api/miniapp/webhooks/{endpoint}/deliveries",
                                      params={"failed": "1"} if failed else {}, headers=headers) as res:
                    assert res.status == status, (res.status, await res.text())
                    return await res.json()

            await get(owner=None, status=401)
            await get(owner=OTHER, failed=True, status=404)
            await get(endpoint=702, failed=True, status=404)
            unfiltered = await get()
            filtered = await get(failed=True)
            assert unfiltered["total"] == 5013 and len(unfiltered["deliveries"]) == 100
            assert {r["status"] for r in unfiltered["deliveries"]} == {"delivered"}
            timings = []
            for _ in range(35):
                start = perf_counter()
                await get(failed=True)
                timings.append((perf_counter() - start) * 1000)
            print(f"HTTP p95={percentile(timings, .95):.2f} ms (35 warmed GETs)")
            if baseline:
                assert {r["status"] for r in filtered["deliveries"]} == {"delivered"}
                print("BEFORE: 0 of 13 failures accessible")
                return
            assert filtered["failed"] == unfiltered["failed"] == 13
            assert [r["id"] for r in filtered["deliveries"]] == list(range(13, 0, -1))
            assert {r["status"] for r in filtered["deliveries"]} == {"failed", "skipped"}
            empty = await get(endpoint=703, failed=True)
            assert empty["total"] == empty["failed"] == 0 and not empty["deliveries"]
            other = await get(endpoint=702, owner=OTHER, failed=True)
            assert other["total"] == other["failed"] == 1
            await pool.execute("UPDATE webhook_deliveries SET status='pending' WHERE endpoint_id=701")
            pending = await get(failed=True)
            assert pending["total"] == 5013 and pending["failed"] == 0 and not pending["deliveries"]
            await pool.execute("UPDATE webhook_deliveries SET status='failed' WHERE endpoint_id=701 AND id<=200")
            bounded = await get(failed=True)
            assert bounded["failed"] == 200 and len(bounded["deliveries"]) == 100
            assert [r["id"] for r in bounded["deliveries"]] == list(range(200, 100, -1))
            print("AFTER: 13 of 13 failures visible, pending excluded, foreign owner rejected, stable order, capped page")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--observe-baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn, args.observe_baseline))
