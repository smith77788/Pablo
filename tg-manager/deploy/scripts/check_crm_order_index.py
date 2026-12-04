"""Measure whether an ordered CRM index earns its cost on the signed GET path.

Run with `python deploy/scripts/check_crm_order_index.py --pg-bin /path/to/pg/bin`
from tg-manager. The index is created only in the transient loopback instance.
Alternating runs report median p50/p95 per mode (three batches per variant).
No deployment, credentials or production data required.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import statistics
from urllib.parse import urlencode

import asyncpg
from aiohttp import TCPConnector, web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import CountedPool, LIST, OWNER, ROOT, USERS, measure, postgres


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-crm-index-rehearsal",
                       "MANAGER_BOT_TOKEN": "1:synthetic-crm-index-rehearsal",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import mini_app_broadcast
    from services.mini_app_auth import make_token

    headers = {"Authorization": "Bearer " + make_token(OWNER, os.environ["BOT_TOKEN"])}
    pool = await asyncpg.create_pool(dsn, min_size=6, max_size=6)
    counted = CountedPool(pool)
    try:
        await pool.execute((ROOT / "schema_v138.sql").read_text())
        await pool.execute("""
            INSERT INTO unified_contacts(owner_id, first_name, last_name, username,
                phones, tags, notes, custom_fields, discovered_at)
            SELECT owner, 'контакт '||g, 'группа '||(g%40), 'fixture_'||g,
                jsonb_build_array('+38000'||g), ARRAY['fixture','team-'||(g%12)],
                'отметка '||(g%100),
                jsonb_build_object('crm_client',g%2=0,'padding',repeat(md5(g::text),150)),
                now() - (g/2)*interval '1 second'
            FROM generate_series($1::int,$1::int+3) owner
            CROSS JOIN generate_series(1,5000) g
        """, OWNER)
        await pool.execute("ANALYZE unified_contacts")
        app = web.Application()
        mini_app_broadcast.setup_routes(app, counted)
        async with TestClient(TestServer(app), connector=TCPConnector(limit=USERS)) as client:
            def path(**params):
                return LIST + "?" + urlencode({"facets": "0", **params})

            modes = {
                "early_pages": [path(offset=i) for i in (0,50,100,150)],
                "deep_pages": [path(offset=i) for i in (1000,2300,4200,4950)],
                "tagged_pages": [path(offset=i, tag="team-5") for i in (0,50,100,150)],
                "multiword_search": [path(q=q) for q in ("контакт группа","группа 17","контакт 501")],
                "rare_search": [path(q=q) for q in ("fixture_4999","floating_no_match","fixture_5000")],
            }
            async def sample():
                rows = {}
                for paths in modes.values():
                    for url in paths:
                        async with client.get(url, headers=headers) as response:
                            assert response.status == 200
                            rows[url] = await response.json()
                return rows
            before = await sample()
            assert before[modes["multiword_search"][0]]["total"] == 5000
            assert before[modes["rare_search"][0]]["total"] == 1
            assert before[modes["rare_search"][1]]["total"] == 0
            results = {label: {"before": [], "after": []} for label in modes}
            # Balance which variant runs first across pairs of warm measurements.
            for indexed in (False, True, True, False, False, True):
                if indexed:
                    await pool.execute("""
                        CREATE INDEX IF NOT EXISTS bench_crm_owner_discovered
                            ON unified_contacts(owner_id, discovered_at DESC, id)
                    """)
                else:
                    await pool.execute("DROP INDEX IF EXISTS bench_crm_owner_discovered")
                await pool.execute("ANALYZE unified_contacts")
                assert await sample() == before
                for name, paths in modes.items():
                    results[name]["after" if indexed else "before"].append(
                        await measure(client, paths, headers, counted))
            for mode, steps in results.items():
                print(mode, json.dumps({label: {
                    key: statistics.median(r[key] for r in runs) for key in runs[0]
                } for label, runs in steps.items()}))
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    options = parser.parse_args()
    with postgres(options.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
