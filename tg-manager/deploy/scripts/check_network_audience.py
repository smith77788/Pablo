"""Check the dashboard's unique audience through signed HTTP on disposable PostgreSQL."""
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

OWNER, OTHER, BENCH = 5501, 5502, 5503
TOKEN = "1:synthetic-network-audience"
PATH = "/api/miniapp/analytics"


async def seed(pool: asyncpg.Pool) -> None:
    await pool.execute((ROOT / "schema.sql").read_text())
    await pool.execute("""
        ALTER TABLE managed_bots ADD COLUMN deleted_at timestamptz;
        CREATE TABLE tg_accounts (owner_id bigint, is_active bool, acc_status text, trust_score real);
        CREATE TABLE operation_audit (owner_id bigint, occurred_at timestamptz, result text);
        CREATE TABLE operation_queue (owner_id bigint, status text);
        CREATE TABLE payments (user_id bigint, status text, created_at timestamptz, amount_usd numeric);
        INSERT INTO managed_bots (token, bot_id, added_by, is_active, deleted_at) VALUES
            ('fixture-1', 1, 5501, true, NULL), ('fixture-2', 2, 5501, true, NULL),
            ('fixture-off', 3, 5501, false, NULL), ('fixture-other', 4, 5502, true, NULL),
            ('fixture-deleted', 5, 5501, false, now());
        INSERT INTO bot_users (bot_id, user_id, is_active, first_seen)
        SELECT b, u, active, now() - make_interval(hours => age)
        FROM (VALUES (1,1,true,250), (2,1,true,2), (1,2,false,245), (2,2,true,3),
                     (1,3,true,48), (2,3,true,1), (2,4,true,4), (4,4,true,600),
                     (1,5,false,29), (3,6,true,5), (4,7,true,6), (5,8,true,7)) s(b,u,active,age);
        INSERT INTO managed_bots (token, bot_id, added_by)
        SELECT 'fixture-' || b, b, CASE WHEN b < 15 THEN 5503 ELSE 6600 + b END
        FROM generate_series(10,64) b;
        INSERT INTO bot_users (bot_id, user_id, first_seen, is_active)
        SELECT b, u + 1000, now() - make_interval(hours => (u * 7 + b * 53) % 3000),
               (u + b) % 10 <> 0
        FROM generate_series(10,64) b CROSS JOIN LATERAL generate_series(
            CASE WHEN b < 15 THEN (b-10)*8000+1 ELSE 1 END,
            CASE WHEN b < 15 THEN (b-10)*8000+12000 ELSE 12000 END
        ) u;
        ANALYZE bot_users;
        ANALYZE managed_bots;
    """)


async def run(dsn: str, baseline: bool) -> None:
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import mini_app_growth
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=2, max_size=6) as pool:
        await seed(pool)
        app = web.Application()
        mini_app_growth.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def read(suffix, uid=OWNER, status=200):
                headers = {"Authorization": "Bearer " + make_token(uid, TOKEN)} if uid else {}
                async with client.get(PATH + suffix, headers=headers) as reply:
                    assert reply.status == status, (reply.status, await reply.text())
                    return await reply.json()

            history_path = "/historical?metric=audience&days=7"
            summary = (await read("/dashboard"))["audience"]
            history_count = sum(x["new_users"] for x in (await read(history_path))["data"])
            print(f"Small fixture: {summary}, 7d chart={history_count}")
            assert summary == {"total_users": 4, "new_24h": 4 if baseline else 1,
                               "new_7d": 4 if baseline else 2}
            assert history_count == (6 if baseline else 2)
            if not baseline:
                assert (await read("/dashboard", uid=OTHER))["audience"] == {
                    "total_users": 2, "new_24h": 1, "new_7d": 1,
                }
                assert sum(x["new_users"] for x in (await read(history_path, uid=OTHER))["data"]) == 1
                assert not (await read(history_path, uid=8811))["data"]
                await read(history_path, uid=None, status=401)
                await read("/dashboard", uid=None, status=401)
                # A logically deleted row must be excluded even with stale is_active.
                await pool.execute("UPDATE managed_bots SET is_active=true WHERE bot_id=5")
                assert (await read("/dashboard"))["audience"] == summary
                assert sum(x["new_users"] for x in (await read(history_path))["data"]) == 2
                # Forced local read failure is not reported as an empty audience.
                await pool.execute("ALTER TABLE bot_users RENAME TO fixture_bot_users")
                try:
                    failed = await read(history_path, status=500)
                    assert "fixture" not in str(failed) and "data" not in failed
                    failed_dashboard = await read("/dashboard", status=500)
                    assert "bot_users" not in str(failed_dashboard) and "audience" not in failed_dashboard
                finally:
                    await pool.execute("ALTER TABLE fixture_bot_users RENAME TO bot_users")
                assert (await read("/dashboard"))["audience"] == summary
                results = await asyncio.gather(*(read(history_path, uid=(OWNER, OTHER)[i % 2])
                                                for i in range(24)))
                assert all(sum(x["new_users"] for x in r["data"]) == (2, 1)[i % 2]
                           for i, r in enumerate(results))
                print("24/24 parallel reads isolated; 401, fail-closed response and recovery verified")

            # 60,000 owned subscription rows and 600,000 platform rows outside scope.
            for path in ("/dashboard", history_path):
                for _ in range(3):
                    await read(path, uid=BENCH)
                timings = []
                for _ in range(25):
                    t0 = perf_counter()
                    await read(path, uid=BENCH)
                    timings.append((perf_counter() - t0)*1000)
                print(f"{path}: p50={percentile(timings,.5):.2f} "
                      f"p95={percentile(timings,.95):.2f} ms (25 warmed GETs)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--observe-baseline", action="store_true")
    args = parser.parse_args()
    if args.observe_baseline:
        # Run this copy of the probe while the target service is at the parent revision.
        print("Measuring baseline")
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn, args.observe_baseline))
