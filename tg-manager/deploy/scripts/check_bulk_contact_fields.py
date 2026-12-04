"""Synthetic PostgreSQL contract and before/after workload for batch contact editing."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from pathlib import Path
from uuid import uuid4

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from check_crm_read_path import ROOT, postgres

OWNER, OUTSIDER = 301, 302
URL = "/api/miniapp/uch/bulk/"


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-bulk",
                       "MANAGER_BOT_TOKEN": "1:synthetic-bulk",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import mini_app_uch
    from services.contacts_hub.bulk_ops_engine import bulk_set_favorite
    from services.mini_app_auth import make_token

    auth = {"Authorization": "Bearer " + make_token(OWNER, os.environ["BOT_TOKEN"])}
    async with asyncpg.create_pool(dsn, min_size=3, max_size=12) as pool:
        await pool.execute((ROOT / "schema_v138.sql").read_text())
        ids = [uuid4() for _ in range(2000)]
        foreign, missing = uuid4(), uuid4()
        await pool.executemany(
            "INSERT INTO unified_contacts(id,owner_id,first_name,is_favorite) VALUES($1,$2,'fixture',$3)",
            [(cid, OWNER, i < 1600) for i, cid in enumerate(ids)] + [(foreign, OUTSIDER, False)],
        )
        before = "UPDATE unified_contacts SET is_favorite=$1, updated_at=NOW() WHERE owner_id=$2 AND id IN (" + (
            ",".join(f"${i+3}" for i in range(len(ids)))) + ")"
        timings = {"previous": [], "current": []}
        for n in range(14):
            async with pool.acquire() as conn:
                for label in (("previous", "current") if n % 2 == 0 else ("current", "previous")):
                    tx = conn.transaction()
                    await tx.start()
                    try:
                        t = time.perf_counter()
                        if label == "previous":
                            assert await conn.execute(before, True, OWNER, *ids) == "UPDATE 2000"
                        else:
                            assert await bulk_set_favorite(conn, OWNER, ids, True) == {
                                "updated": 400, "unchanged": 1600, "unavailable": 0}
                        if n >= 2:
                            timings[label].append((time.perf_counter() - t) * 1000)
                    finally:
                        await tx.rollback()

        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def post(action, data, status=200, headers=auth):
                async with client.post(URL + action, json=data, headers=headers) as resp:
                    assert resp.status == status, (resp.status, await resp.text())
                    return await resp.json()

            await post("favorite", {}, status=401, headers={})
            await post("favorite", {"contact_ids": ["bad"]}, status=400)
            await post("favorite", {"contact_ids": [str(ids[0])], "is_favorite": "false"}, status=400)
            await post("importance", {"contact_ids": [], "level": 3}, status=400)
            await post("rating", {"contact_ids": [], "rating": True}, status=400)
            await post("rating", [], status=400)

            selected = [str(x) for x in [ids[0], ids[-1], ids[-1], foreign, missing]]
            a = await post("favorite", {"contact_ids": selected})
            assert a == {"updated": 1, "unchanged": 1, "unavailable": 2}, a
            b = await post("favorite", {"contact_ids": selected})
            assert b == {"updated": 0, "unchanged": 2, "unavailable": 2}, b
            assert not await pool.fetchval("SELECT is_favorite FROM unified_contacts WHERE id=$1", foreign)

            batch = [str(cid) for cid in ids[10:74]]
            responses = await asyncio.gather(*(post("importance", {
                "contact_ids": batch if i % 2 else batch[::-1], "level": 2,
            }) for i in range(12)))
            assert sorted(r["updated"] for r in responses) == [0] * 11 + [64]
            assert sum(r["unchanged"] for r in responses) == 11 * 64

            await pool.execute("""CREATE FUNCTION fixture_fail_rating() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                  IF OLD.id::text=TG_ARGV[0] AND NEW.user_rating=4 THEN
                    RAISE EXCEPTION 'synthetic fault';
                  END IF;
                  RETURN NEW;
                END $$""")
            await pool.execute(f"""CREATE TRIGGER fixture_fail_rating BEFORE UPDATE ON unified_contacts
                FOR EACH ROW EXECUTE FUNCTION fixture_fail_rating('{ids[24]}')""")
            await post("rating", {"contact_ids": batch, "rating": 4}, status=500)
            assert await pool.fetchval("SELECT count(*) FROM unified_contacts WHERE user_rating=4") == 0
            await pool.execute("DROP TRIGGER fixture_fail_rating ON unified_contacts")
            assert (await post("rating", {"contact_ids": batch, "rating": 4}))["updated"] == 64

        print(json.dumps({"batch": 2000, "changed": 400, "no_rewrite": 1600,
                          "concurrent_retries": 12, "rollback_verified": True,
                          "median_ms": {k: round(statistics.median(v), 2) for k, v in timings.items()}}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin) as fixture_dsn:
        asyncio.run(run(fixture_dsn))
