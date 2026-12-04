"""Verify the owned search observation contract using stored synthetic rows only."""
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

TOKEN = "1:synthetic-local-channel-report"
API = "/api/miniapp/channel_rankings"


class TestPool:
    def __init__(self, pool):
        self.pool, self.fail = pool, False

    async def fetch(self, *args):
        if self.fail:
            raise RuntimeError("database unavailable on isolated fixture")
        return await self.pool.fetch(*args)

async def run(dsn, baseline):
    os.environ.update(DATABASE_URL=dsn, BOT_TOKEN=TOKEN, MANAGER_BOT_TOKEN=TOKEN,
                      PYTHON_DOTENV_DISABLED="1", TG_API_ID="1", TG_API_HASH="fixture")
    from services.mini_app_auth import make_token
    from services.mini_app_rankings import setup_routes

    async with asyncpg.create_pool(dsn, min_size=2, max_size=8) as db:
        for schema in ("schema_v19.sql", "schema_v216_channel_keywords.sql"):
            await db.execute(Path(schema).read_text())
        await db.execute("""
            INSERT INTO managed_channels(owner_id,acc_id,channel_id,title)
            SELECT 38,1, -1000000000000-i, 'Same title' FROM generate_series(1,720) i;
            INSERT INTO channel_tracked_keywords(owner_id,channel_id,keyword)
            SELECT 38,channel_id,'same keyword' FROM managed_channels ORDER BY channel_id DESC;
            -- Alternate owner in the same Telegram ID namespace, plus an
            -- obsolete tracked key whose old owner no longer has a resource.
            INSERT INTO managed_channels(owner_id,acc_id,channel_id,title)
            VALUES (39,2,-1000000000001,'Foreign title'), (39,2,-1000000001000,'Reassigned');
            INSERT INTO channel_tracked_keywords(owner_id,channel_id,keyword)
            VALUES (39,-1000000000001,'other keyword'), (38,-1000000001000,'retired keyword');
            INSERT INTO channel_search_rankings(keyword_id,channel_id,position,checked_at)
            SELECT k.id,k.channel_id,4,NOW() - j * interval '1 hour'
            FROM channel_tracked_keywords k CROSS JOIN generate_series(3,32) j
            WHERE k.id > 4 AND k.owner_id=38;
            INSERT INTO channel_search_rankings(keyword_id,channel_id,position,checked_at)
            VALUES (2,-1000000000002,NULL,NOW()-interval '10 days'),
                   (3,-1000000000003,5,NOW()-interval '4 hours'),
                   (3,-1000000000003,3,NOW()-interval '4 hours'),
                   (3,-1000000000003,1,NOW()+interval '1 day'),
                   (4,-1000000000010,1,NOW()),
                   (4,-1000000000004,0,NOW());
            UPDATE managed_channels SET title='Z demo %_ tail',username='exact_demo' WHERE owner_id=38 AND channel_id=-1000000000720;
            ANALYZE;
        """)
        pool = TestPool(db)
        app = web.Application()
        setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def get(uid=38, query=""):
                headers = {"Authorization": "Bearer " + make_token(uid, TOKEN)} if uid else {}
                async with client.get(API+query, headers=headers) as r:
                    return r.status, await r.json(), r.headers.get("Cache-Control")
            assert (await get(None))[0] == 401
            samples = await asyncio.gather(*(get(38+i%2) for i in range(16)))
            for i, (status, result, _) in enumerate(samples):
                assert status == 200
                if i % 2:
                    assert [row["keyword"] for row in result["keywords"]] == ["other keyword"]
                else:
                    assert not any(row["title"] == "Foreign title" for row in result["keywords"])
            first = samples[0][1]
            assert len(first["keywords"]) == 500
            if baseline:
                assert "page" not in first
                _, legacy, _ = await get(query="?offset=500")
                assert legacy == first
                assert next(row for row in first["keywords"] if row["id"] == 3)["position"] == 1
            else:
                assert first["page"] == {"offset":0,"limit":500,"shown":500,"has_more":True,"total":720}
                assert samples[0][2] == "private, no-store"
                _, second, _ = await get(query="?offset=500")
                merged = first["keywords"] + second["keywords"]
                assert [r["id"] for r in merged] == list(range(1,721))
                assert all(isinstance(row["channel_id"], str) for row in merged)
                assert not [r for r in merged if r["keyword"]=="retired keyword"]
                assert all(merged[i]["observation"] == state
                           for i,state in enumerate(["never_measured","unpositioned","position_recorded","never_measured"]))
                assert merged[1]["checked_at"] and merged[1]["position"] is None
                assert not merged[0]["checked_at"]
                assert merged[2]["position"] == 3 and merged[2]["prev_position"] == 5
                assert merged[2]["checked_at"] == merged[2]["previous_checked_at"]
                for q in ("%25_", "%40Exact_demo", "TAIL"):
                    _, filtered, _ = await get(query="?limit=60&q="+q)
                    assert [r["id"] for r in filtered["keywords"]] == [720]
                    assert filtered["page"]["total"]==1 and not filtered["page"]["has_more"]
                _, private, _ = await get(39, "?q=TAIL")
                assert private["page"]["total"]==0
                _, past, _ = await get(query="?offset=750")
                assert not past["keywords"] and past["page"]["total"] == 720 and not past["page"]["has_more"]
            pool.fail = True
            status, failed, _ = await get()
            assert status == (200 if baseline else 503)
            assert ("keywords" in failed) is baseline
            pool.fail = False
            runs = []
            for i in range(18):
                start = time.perf_counter()
                status, payload, _ = await get()
                assert status == 200 and len(payload["keywords"])==500
                if i>=3:
                    runs.append((time.perf_counter()-start)*1000)
            print(json.dumps(dict(baseline=baseline, tracked=720,
                                  accessible=500 if baseline else 720,
                                  p50_ms=round(median(runs),2), slowest_ms=round(max(runs),2),
                                  failure_status=200 if baseline else 503)))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin", type=Path, required=True)
    p.add_argument("--baseline", action="store_true")
    args = p.parse_args()
    with postgres(args.pg_bin.resolve()) as dsn:
        asyncio.run(run(dsn, args.baseline))
