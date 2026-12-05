"""Signed archive analytics, tested and benchmarked on disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import resource
from statistics import median
import time

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import postgres

TOKEN = "1:synthetic-local-vault-report"
API = "/api/miniapp/vault/analytics"


class CountedPool:
    def __init__(self, pool):
        self.pool, self.fail, self.result_rows = pool, False, 0

    async def fetch(self, *args):
        if self.fail:
            raise RuntimeError("synthetic DB failure")
        rows = await self.pool.fetch(*args)
        self.result_rows += len(rows)
        return rows

    async def fetchrow(self, *args):
        if self.fail:
            raise RuntimeError("synthetic DB failure")
        row = await self.pool.fetchrow(*args)
        self.result_rows += int(row is not None)
        return row


async def run(dsn, baseline, size):
    os.environ.update(PYTHON_DOTENV_DISABLED="1", BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN,
                      DATABASE_URL=dsn, TG_API_ID="1", TG_API_HASH="synthetic")
    from services.mini_app_auth import make_token
    from services.mini_app_vault import setup_routes
    from services.vault_analytics import analyze_dialogs

    async with asyncpg.create_pool(dsn, min_size=2, max_size=4,
                                   server_settings={"timezone": "America/New_York"}) as raw:
        await raw.execute(Path("schema_v163.sql").read_text())
        await raw.execute("""
            INSERT INTO vault_messages(owner_id,chat_id,msg_id,direction,peer_name,msg_date)
            VALUES
                (38,10,1,'out','Old',NOW()-interval '72 hours'),
                (38,10,2,'in','Old',NOW()-interval '48 hours'),
                (38,10,3,'out','New',NOW()-interval '47 hours 55 minutes'),
                (38,11,1,'in','Own only',NOW()-interval '19 hours'),
                (38,12,1,'in','Zero delay',NOW()-interval '18 hours'),
                (38,12,2,'out','Zero delay',NOW()-interval '18 hours'),
                (38,13,1,'in','Future',NOW()+interval '12 hours'),
                (38,14,1,'in','Before period',NOW()-interval '31 days'),
                (38,15,1,'in','No date',NULL),
                (39,10,1,'out','Other only',NOW()-interval '20 hours');
        """)
        await raw.execute("""
            INSERT INTO vault_messages(owner_id,chat_id,msg_id,direction,peer_name,msg_date)
            SELECT 41, 1000 + i % 500, i, CASE WHEN i/500%3=0 THEN 'out' ELSE 'in' END,
                   'Peer ' || i%500, NOW()-interval '15 days' + i*interval '2 seconds'
            FROM generate_series(1, $1::int) i;
        """, size)
        await raw.execute("ANALYZE vault_messages")
        pool = CountedPool(raw)
        app = web.Application()
        setup_routes(app, pool)

        async with TestClient(TestServer(app)) as client:
            async def get(owner=None, extra=""):
                h = {} if owner is None else {"Authorization": "Bearer " + make_token(owner, TOKEN)}
                async with client.get(API + extra, headers=h) as r:
                    return r.status, await r.json(), r.headers.get("Cache-Control")

            assert (await get())[0] == 401
            assert (await get(38, "?owner_id=39"))[0] == 403
            reads = await asyncio.gather(*(get(38 + i % 2) for i in range(16)))
            a, b = reads[:2]
            assert all(reply == (a,b)[i % 2] for i, reply in enumerate(reads))
            assert a[0] == b[0] == 200
            assert a[1]["total"] == (7 if baseline else 6)
            assert a[1]["replied_dialogs"] == 2 and a[1]["median_response_min"] == 2.5
            assert a[1]["unanswered_dialogs"] == (2 if baseline else 1)
            assert b[1]["total"] == 1 and b[1]["top_peers"][0]["name"] == "Other only"
            assert "Other only" not in str(a[1])
            empty = await get(42, "?days=900")
            assert empty[0] == 200 and empty[1]["total"] == 0 and empty[1]["days"] == 180
            short = await get(38, "?days=1")
            assert short[1]["total"] == (4 if baseline else 3)
            if not baseline:
                assert a[2] == "private, no-store"
                assert a[1]["top_peers"][0]["name"] == "New"
            pool.fail = True
            status, failure, _ = await get(38)
            assert status == (200 if baseline else 503)
            assert ("total" in failure) is baseline
            pool.fail = False
            assert (await get(38))[0] == 200
            for _ in range(3):
                assert (await get(41))[0] == 200
            before = pool.result_rows
            timings, pauses = [], []

            async def tick():
                while True:
                    start = time.perf_counter()
                    await asyncio.sleep(0.005)
                    pauses.append((time.perf_counter() - start - 0.005) * 1000)

            t = asyncio.create_task(tick())
            try:
                for _ in range(15):
                    start = time.perf_counter()
                    status, payload, _ = await get(41)
                    assert status == 200, payload
                    assert payload["total"] == size
                    timings.append((time.perf_counter() - start)*1000)
            finally:
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
            measured_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            oracle = analyze_dialogs([dict(r) for r in await raw.fetch("""
                SELECT chat_id,direction,peer_name,msg_date FROM vault_messages
                WHERE owner_id=41 ORDER BY chat_id,msg_date DESC
            """)])
            for key, value in oracle.items():
                if key == "top_peers" and baseline:
                    continue  # old ties had unspecified order
                assert payload[key] == value, (key, payload[key], value)
            print(json.dumps(dict(baseline=baseline, messages=size,
                                  result_rows=(pool.result_rows-before)//15,
                                  p50_ms=round(median(timings),2),
                                  p95_ms=round(sorted(timings)[14],2),
                                  max_loop_pause_ms=round(max(pauses),2),
                                  max_process_rss_mib=round(measured_rss/1024,1),
                                  failure_status=200 if baseline else 503)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--size", type=int, default=120_000)
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve()) as url:
        asyncio.run(run(url, args.baseline, args.size))
