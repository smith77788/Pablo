"""Read the Mini App calendar against disposable PostgreSQL; no workers run."""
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
TOKEN = "1:synthetic-calendar"


async def run(dsn: str, observe_baseline: bool) -> None:
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import mini_app_planner
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        for name in ("schema.sql", "schema_v2.sql", "schema_v27.sql"):
            await pool.execute((ROOT / name).read_text())
        await pool.execute("""
            ALTER TABLE managed_bots ADD COLUMN deleted_at timestamptz;
            ALTER TABLE operation_queue ADD COLUMN label text, ADD COLUMN scheduled_for timestamptz,
              ADD COLUMN last_error text;
            ALTER TABLE scheduled_broadcasts ADD COLUMN repeat_interval_min int, ADD COLUMN broadcast_id bigint;

            INSERT INTO managed_bots(bot_id, token, username, added_by)
            VALUES (701,'fixture-a','own_test',301), (702,'fixture-b','other_test',302);

            INSERT INTO scheduled_broadcasts(bot_id,message_text,execute_at,status,created_by)
            VALUES (701,'soon-bot',now()+interval '1 hour','pending',301),
                   (701,'already-due-bot',now()-interval '4 minutes','pending',301),
                   (702,'other-bot',now()+interval '30 minutes','pending',302);
            INSERT INTO scheduled_broadcasts(bot_id,message_text,execute_at,status,created_by)
            SELECT 701,'future bot '||n,now()+interval '4 days','pending',301 FROM generate_series(1,230) AS n;
            INSERT INTO scheduled_broadcasts(bot_id,message_text,execute_at,status,created_by)
            SELECT 701,'history bot '||n,now()-interval '2 days','missed',301 FROM generate_series(1,210) AS n;

            INSERT INTO operation_queue(owner_id,op_type,status,label,scheduled_for,params)
            VALUES (301,'check_accounts_health','scheduled','soon-op',now()+interval '2 hours','{}'),
                   (301,'check_accounts_health','pending','already-due-op',now()-interval '5 minutes','{}'),
                   (302,'check_accounts_health','scheduled','other-op',now()+interval '20 minutes','{}');
            INSERT INTO operation_queue(owner_id,op_type,status,label,scheduled_for,params)
            SELECT 301,'check_accounts_health','pending','future op '||n,now()+interval '5 days',
                   '{"repeat_interval_min":360}' FROM generate_series(1,230) AS n;
            INSERT INTO operation_queue(owner_id,op_type,status,label,finished_at,params)
            SELECT 301,'check_accounts_health','failed','history op '||n,now()-interval '1 day',
                   '{"repeat_interval_min":360}' FROM generate_series(1,210) AS n;
        """)
        app = web.Application()
        mini_app_planner.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def get(uid=OWNER, status=200, limit=15):
                headers = {"Authorization": "Bearer " + make_token(uid, TOKEN)} if uid else {}
                async with client.get("/api/miniapp/planner", params={"limit": str(limit)}, headers=headers) as res:
                    assert res.status == status, (res.status, await res.text())
                    return await res.json()

            def labels(data):
                return {(row["title"] if row["kind"] == "operation" else row["text"])
                        for row in data["upcoming"]}

            await get(None, 401)
            sample = await get()
            timings = []
            for _ in range(35):
                start = perf_counter()
                await get()
                timings.append((perf_counter() - start) * 1000)
            print(f"HTTP p50={percentile(timings, .5):.2f} ms p95={percentile(timings, .95):.2f} ms (35 warmed requests)")
            print("sample counts:", sample["counts"],
                  "due shown:", labels(sample) & {"soon-op", "soon-bot"}, "history:", len(sample["history"]))
            if observe_baseline:
                assert not labels(sample) & {"soon-op", "soon-bot"}
                assert sample["counts"]["next_24h"] == 0
                return

            assert {"soon-op", "soon-bot", "already-due-op", "already-due-bot"} <= labels(sample)
            assert sample["counts"] == {"upcoming": 464, "recurring": 230, "next_24h": 2, "failed": 420}
            assert sample["page"]["total"] == 420 and len(sample["history"]) == 15
            assert sample["page"]["has_more"] and len(sample["upcoming"]) == 400
            assert labels({"upcoming": sample["upcoming"][:4]}) == {
                "soon-op", "soon-bot", "already-due-op", "already-due-bot",
            }
            assert not labels(sample) & {"other-op", "other-bot"}
            assert labels(await get(OTHER)) == {"other-op", "other-bot"}
            assert [row["id"] for row in (await get())["history"]] == [row["id"] for row in sample["history"]]

            await pool.execute("""
                INSERT INTO operation_queue(owner_id,op_type,status,label,scheduled_for,params)
                VALUES (301,'check_accounts_health','scheduled','legacy-repeat',now()+interval '1 hour',
                        '{"repeat_interval_min":"старый формат"}'),
                       (301,'check_accounts_health','done','one-shot-history',now()-interval '4 hours','{}');
            """)
            legacy = await get()
            preview = next(row for row in legacy["upcoming"] if row["title"] == "legacy-repeat")
            assert preview["repeat_min"] == 0 and legacy["counts"]["next_24h"] == 3
            assert legacy["page"]["total"] == 421
            assert legacy["history"][0]["title"] == "one-shot-history"
            assert not next(row for row in legacy["upcoming"] if row["title"] == "already-due-op")["editable"]
            print("OK: due + history both visible, full counts, stable order, owner scope and malformed repeat")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--observe-baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn, args.observe_baseline))
