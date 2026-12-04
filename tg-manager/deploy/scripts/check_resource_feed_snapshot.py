"""Signed, local HTTP comparison of the editorial feed against disposable PostgreSQL."""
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

TOKEN = "1:synthetic-resource-feed-proof"
OWNER, OTHER, LARGE = 7731, 7732, 7733
PATH = "/api/miniapp/resource_feed"
SCHEMA = ("schema_v19.sql", "schema_v234_va_reference_channels.sql",
          "schema_v237_va_news_inbox.sql", "schema_v222_va_channel_brain.sql")


class Boundary:
    """Commit one owner's fixture change immediately after the first read."""

    def __init__(self, pool):
        self.pool = pool
        self.change = False
        self.fail = False
        self.reads = 0

    async def _run(self, method, sql, *args):
        self.reads += 1
        if self.fail:
            raise asyncpg.CannotConnectNowError("synthetic storage outage")
        data = await getattr(self.pool, method)(sql, *args)
        if self.change:
            self.change = False
            async with self.pool.acquire() as conn, conn.transaction():
                await conn.execute("DELETE FROM va_reference_channels WHERE owner_id=$1 AND channel_id=11", OWNER)
                await conn.execute("UPDATE va_channel_brain SET pillars='[\"After\"]' WHERE owner_id=$1", OWNER)
        return data

    async def fetchval(self, sql, *args):
        return await self._run("fetchval", sql, *args)

    async def fetchrow(self, sql, *args):
        return await self._run("fetchrow", sql, *args)

    async def fetch(self, sql, *args):
        return await self._run("fetch", sql, *args)


async def seed(pool):
    for name in SCHEMA:
        await pool.execute((ROOT / name).read_text())
    await pool.execute("""
        INSERT INTO managed_channels(owner_id,acc_id,channel_id) VALUES
          (7731,1,11),(7731,1,12),(7732,2,21),(7733,3,31);
        INSERT INTO va_reference_channels(owner_id,channel_id,ref_username,kind,stats) VALUES
          (7731,11,'alpha_feed','example','{"latest_topics":[{"message_id":1,"text":"Before one"}]}'),
          (7731,12,'beta_feed','own','{"latest_topics":[{"message_id":2,"text":"Before two"}]}'),
          (7732,21,'other_feed','own','{"latest_topics":[{"message_id":6,"text":"Foreign"}]}'),
          (7731,21,'invalid_ref','own','{"latest_topics":[{"message_id":5,"text":"Wrong owner"}]}');
        INSERT INTO va_channel_brain(owner_id,channel_key,pillars)
          VALUES (7731,'one','["Before"]'),(7732,'two','["Foreign"]');
        INSERT INTO va_reference_channels(owner_id,channel_id,ref_username,kind)
          SELECT 7733,31,'load_'||s,CASE WHEN s % 5=0 THEN 'example' ELSE 'competitor' END
          FROM generate_series(1,60) s;
        INSERT INTO va_channel_brain(owner_id,channel_key,pillars)
          SELECT 7733,'large',
                 jsonb_agg('topic '||t ORDER BY t) FROM generate_series(1,20)t;
        INSERT INTO va_news_inbox(owner_id,channel_id,signal_hash,source_username,
                                  source_message_id,published_at,source_text)
          SELECT 7733,31,'signal_'||s||'_'||n,'load_'||s,n,
                 '2026-12-01 12:00:00+00'::timestamptz + n * interval '1 second',
                 'topic '||(n%20+1)||' '||repeat(md5((s*n)::text),10)
          FROM generate_series(1,60) s CROSS JOIN generate_series(1,100)n;
        INSERT INTO va_news_inbox(owner_id,channel_id,signal_hash,source_username,
                                  source_message_id,published_at,source_text)
          SELECT 7732,21,'foreign_'||n,'other_feed',1000+n,now(),'Foreign row'
          FROM generate_series(1,20000)n;
        ANALYZE va_news_inbox;
    """)


async def run(dsn: str, baseline: bool):
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import mini_app_resource_feed as feed
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=2, max_size=6) as pool:
        await seed(pool)
        proxy = Boundary(pool)
        app = web.Application()
        feed.setup_routes(app, proxy)

        async with TestClient(TestServer(app)) as client:
            async def get(uid=OWNER, status=200, **params):
                headers = {"Authorization": "Bearer " + make_token(uid, TOKEN)} if uid else {}
                async with client.get(PATH, headers=headers, params=params) as response:
                    assert response.status == status, (response.status, await response.text())
                    return await response.json() if status == 200 else await response.text()

            full = await get(limit=100)
            assert full["page"] == {"offset": 0, "limit": 100, "total": 2, "shown": 2, "has_more": False}
            assert full["sources"] == ["alpha_feed", "beta_feed"] and full["topics"] == ["Before"]
            assert [i["source"] for i in full["items"]] == ["beta_feed", "alpha_feed"]
            assert (await get(limit=1))["items"][0]["key"] == full["items"][0]["key"]
            assert (await get(limit=1, offset=1))["items"][0]["key"] == full["items"][1]["key"]
            empty = await get(limit=1, offset=999)
            assert not empty["items"] and empty["page"]["total"] == 2 and not empty["page"]["has_more"]

            proxy.reads, proxy.change = 0, True
            boundary = await get(limit=100)
            calls = proxy.reads
            assert calls == (4 if baseline else 1), calls
            assert boundary["page"]["total"] == 2
            assert boundary["page"]["shown"] == (1 if baseline else 2)
            assert boundary["page"]["has_more"] is baseline
            assert boundary["sources"] == (["beta_feed"] if baseline else ["alpha_feed", "beta_feed"])
            assert boundary["topics"] == (["After"] if baseline else ["Before"])
            new = await get(limit=100)
            assert new["page"]["total"] == new["page"]["shown"] == 1 and new["topics"] == ["After"]
            assert new["sources"] == ["beta_feed"] and not new["page"]["has_more"]

            await get(uid=None, status=401)
            parallel = await asyncio.gather(*(get(uid, limit=1) for uid in [OWNER, OTHER] * 12))
            assert [d["items"][0]["source"] for d in parallel] == ["beta_feed", "other_feed"] * 12
            proxy.fail = True
            try:
                assert "synthetic storage outage" not in await get(status=500)
            finally:
                proxy.fail = False
            assert (await get())["page"]["total"] == 1

            print(f"Database calls {calls}; concurrent-change response {boundary['page']['shown']} of "
                  f"{boundary['page']['total']}, more={boundary['page']['has_more']}; "
                  "24/24 owner-scoped parallel reads; storage error failed closed and recovered")
            for params in ({"mode": "added", "limit": 30}, {"mode": "work", "q": "topic", "limit": 30}):
                page = await get(LARGE, **params)
                assert page["page"]["total"] == 6000 and len(page["sources"]) == 60 and len(page["topics"]) == 20
                assert all(i["source"].startswith("load_") for i in page["items"])
                for _ in range(5):
                    await get(LARGE, **params)
                timings = []
                for _ in range(25):
                    start = perf_counter()
                    await get(LARGE, **params)
                    timings.append((perf_counter() - start) * 1000)
                print(f"{params['mode']} 6,000 owned, 20,000 foreign rows; 25 warmed requests; "
                      f"p50 {percentile(timings, 0.5):.2f} ms, p95 {percentile(timings, 0.95):.2f} ms, "
                      f"p99 {percentile(timings, 0.99):.2f} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin) as dsn:
        asyncio.run(run(dsn, args.baseline))
