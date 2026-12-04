"""Compare signed Work Center GETs on a disposable PostgreSQL instance.

Run from tg-manager: python deploy/scripts/check_work_center_read_perf.py --pg-bin /path/to/pg/bin
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from statistics import median
from unittest.mock import patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import CountedPool, ROOT, measure, postgres
from check_work_center import OWNER, OTHER, PATH

BASELINE = """
        WITH eligible AS MATERIALIZED (
            SELECT c.contact_id, c.stage, c.next_reminder_at, c.next_reminder_text,
                   c.updated_at, u.first_name, u.last_name, u.username,
                   CASE WHEN c.next_reminder_at < $2 THEN 'overdue'
                        WHEN c.next_reminder_at < $3 THEN 'today'
                        ELSE 'upcoming' END AS bucket
            FROM contact_crm c
            JOIN unified_contacts u ON u.id=c.contact_id AND u.owner_id=c.owner_id
            WHERE c.owner_id=$1 AND c.next_reminder_at IS NOT NULL
        ), totals AS (
            SELECT COUNT(*) FILTER (WHERE bucket='overdue') AS overdue,
                   COUNT(*) FILTER (WHERE bucket='today') AS today,
                   COUNT(*) FILTER (WHERE bucket='upcoming') AS upcoming
            FROM eligible
        ), chosen AS (
            SELECT * FROM eligible WHERE bucket=$4
            ORDER BY next_reminder_at, contact_id LIMIT $5 OFFSET $6
        )
        SELECT totals.*, chosen.* FROM totals LEFT JOIN chosen ON TRUE
        ORDER BY chosen.next_reminder_at, chosen.contact_id
"""


class ComparisonPool(CountedPool):
    baseline = False

    async def fetch(self, sql, uid, now, boundary, limit, offset):
        self.counts["fetch"] += 1
        if self.baseline:
            bucket = next(k for k, expr in self.predicates.items() if f"AND ({expr})" in sql)
            return await self.pool.fetch(BASELINE, uid, now, boundary, bucket, limit, offset)
        return await self.pool.fetch(sql, uid, now, boundary, limit, offset)


KYIV = ZoneInfo("Europe/Kyiv")
SPRING = datetime(2026, 3, 28, 22, tzinfo=timezone.utc)
FALL = datetime(2026, 10, 24, 21, tzinfo=timezone.utc)
FIXED = SPRING + timedelta(hours=10)
ROWS = 5000


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:fixture-work-center-perf",
                       "MANAGER_BOT_TOKEN": "1:fixture-work-center-perf",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import mini_app_crm
    from services.contacts_hub import workbench
    from services.mini_app_auth import make_token

    def auth(owner):
        return {"Authorization": "Bearer " + make_token(owner, os.environ["BOT_TOKEN"])}

    async with asyncpg.create_pool(dsn, min_size=6, max_size=6) as pool:
        for name in ("schema_v138.sql", "schema_v148.sql"):
            await pool.execute((ROOT / name).read_text())
        await pool.execute("""
            INSERT INTO unified_contacts(id,owner_id,first_name,username)
            SELECT md5(owner::text||':'||g)::uuid, owner,
                   CASE WHEN g%10<>0 THEN 'Contact '||g END, 'handle_'||g
            FROM generate_series($1::int,$2::int) owner CROSS JOIN generate_series(1,$3) g
        """, OWNER, OTHER+2, ROWS)
        await pool.execute("""
            INSERT INTO contact_crm(owner_id,contact_id,next_reminder_at,next_reminder_text)
            SELECT owner, md5(owner::text||':'||g)::uuid,
                   $4::timestamptz + (g/50 - 50)*interval '1 hour',
                   repeat(md5(owner::text||':'||g), 19)
            FROM generate_series($1::int,$2::int) owner CROSS JOIN generate_series(1,$3) g
        """, OWNER, OTHER+2, ROWS, FIXED)
        foreign_id = await pool.fetchval("SELECT id FROM unified_contacts WHERE owner_id=$1 LIMIT 1", OTHER)
        await pool.execute("INSERT INTO contact_crm(owner_id,contact_id,next_reminder_at,next_reminder_text) "
                           "VALUES($1,$2,$3,'foreign-row')", OWNER, foreign_id, FIXED)
        await pool.execute("VACUUM ANALYZE unified_contacts")
        await pool.execute("VACUUM ANALYZE contact_crm")

        counted = ComparisonPool(pool)
        counted.predicates = workbench._BUCKET_PREDICATES
        original_queue = workbench.queue

        def url(bucket, offset=0, tz="Europe/Kyiv"):
            return PATH + "?" + urlencode({"bucket": bucket, "offset": offset, "tz": tz})

        for reference, expected in ((SPRING, 23), (FALL, 25)):
            assert workbench.local_morning(reference, KYIV, 0).astimezone(timezone.utc) - reference == timedelta(hours=expected)
            midnight = reference + timedelta(hours=expected)
            for delta, bucket in ((timedelta(microseconds=-1), "today"), (timedelta(), "upcoming")):
                cid = await pool.fetchval("INSERT INTO unified_contacts(owner_id) VALUES(909) RETURNING id")
                await pool.execute("INSERT INTO contact_crm(owner_id,contact_id,next_reminder_at) VALUES(909,$1,$2)",
                                   cid, midnight + delta)
                for baseline in (True, False):
                    counted.baseline = baseline
                    result = await original_queue(counted, 909, KYIV, reference, bucket, 0)
                    assert str(cid) in {task["contact_id"] for task in result["tasks"]}
        counted.baseline = False

        async def frozen_queue(pool, uid, zone, _now, bucket, offset):
            return await original_queue(pool, uid, zone, FIXED, bucket, offset)

        app = web.Application()
        mini_app_crm.setup_routes(app, counted)
        with patch.object(workbench, "queue", new=frozen_queue):
            async with TestClient(TestServer(app)) as client:
                async def get(path, owner=OWNER):
                    async with client.get(path, headers=auth(owner)) as response:
                        assert response.status == 200
                        return await response.json()

                # Cover ties across consecutive pages; deep, final and past-end
                # offsets; unrelated owners; empty queues; and zone-dependent counts.
                paths = [url(b, n, tz) for b in workbench.BUCKETS
                         for n in (0, 24, 120, 2200, ROWS+24) for tz in ("UTC", "Europe/Kyiv")]
                async def snapshots():
                    return [await get(path, u) for u in (OWNER, OTHER, 908) for path in paths]
                counted.baseline = True
                before = await snapshots()
                counted.baseline = False
                assert before == await snapshots()
                first = await get(url("today"))
                second = await get(url("today", 24))
                ids = [t["contact_id"] for t in first["tasks"] + second["tasks"]]
                assert len(ids) == len(set(ids)) == 48 and first["has_more"]
                # First and second pages share the same due time, with UUID tie-breakers.
                assert first["tasks"][0]["due"] == second["tasks"][-1]["due"] == FIXED.isoformat()
                assert ids == sorted(ids)
                assert sum(first["counts"].values()) == ROWS
                assert "foreign-row" not in json.dumps(before)
                assert not {t["contact_id"] for t in first["tasks"]} & {
                    t["contact_id"] for t in (await get(url("today"), OTHER))["tasks"]}
                assert (await get(url("upcoming", ROWS+24)))["has_more"] is False
                modes = {
                    bucket: [url(bucket, n) for n in (0, 24, 120)]
                    for bucket in workbench.BUCKETS
                }
                modes["deep"] = [url("overdue", 2200), url("upcoming", 1800)]
                results = {mode: {"baseline": [], "candidate": []} for mode in modes}
                for baseline in (True, False, False, True, True, False):
                    counted.baseline = baseline
                    for mode, urls in modes.items():
                        results[mode]["baseline" if baseline else "candidate"].append(
                            await measure(client, urls, auth(OWNER), counted))
                metrics = {
                    mode: {variant: {k: median(row[k] for row in runs) for k in runs[0]}
                           for variant, runs in variants.items()}
                    for mode, variants in results.items()
                }
                for variants in metrics.values():
                    assert variants["baseline"]["mean_bytes"] == variants["candidate"]["mean_bytes"]
                    assert variants["baseline"]["sql_per_request"] == variants["candidate"]["sql_per_request"] == 1
                print(json.dumps({"owner_reminders": ROWS, "total_reminders": 4*ROWS+5,
                                  "comparisons": len(before), "requests_per_batch": 144,
                                  "parallel": 24, "results": metrics}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
