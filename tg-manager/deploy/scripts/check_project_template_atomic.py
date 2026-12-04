"""Verify local template creation with signed HTTP and disposable PostgreSQL."""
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

OWNER, OTHER = 7101, 7102
TOKEN = "1:synthetic-project"


async def run(dsn: str, baseline: bool) -> None:
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import mini_app_networks
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=4, max_size=10) as pool:
        for name in ("schema_v156.sql", "schema_v231_network_description.sql"):
            await pool.execute((ROOT / name).read_text())
        await pool.execute("""
            CREATE FUNCTION fixture_edge() RETURNS trigger AS $$
            DECLARE name_at_insert text;
            BEGIN
                SELECT name INTO name_at_insert FROM network_instances WHERE id=NEW.instance_id;
                IF name_at_insert = 'Broken' AND EXISTS
                   (SELECT 1 FROM network_edges WHERE instance_id=NEW.instance_id) THEN
                    RAISE EXCEPTION 'synthetic storage fault after first edge';
                ELSIF name_at_insert = 'Suppressed' THEN
                    RETURN NULL;
                ELSIF name_at_insert = 'Delayed' THEN
                    PERFORM pg_advisory_xact_lock(197101);
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            CREATE TRIGGER fixture_edge BEFORE INSERT ON network_edges
            FOR EACH ROW EXECUTE FUNCTION fixture_edge();
        """)
        app = web.Application()
        mini_app_networks.setup_routes(app, pool)
        path = "/api/miniapp/networks"
        async with TestClient(TestServer(app)) as client:
            def auth(uid):
                return {"Authorization": "Bearer " + make_token(uid, TOKEN)} if uid else {}

            async def create(name, template="tree", uid=OWNER, *, body=None):
                async with client.post(path, headers=auth(uid), json=body if body is not None else {
                    "name": name, "template": template, "description": "Синтетический стенд",
                }) as response:
                    return response.status, await response.json()

            async def entries(uid, name):
                return await pool.fetch("""
                    SELECT n.id, n.description,
                           (SELECT count(*) FROM network_nodes WHERE instance_id=n.id) AS nodes,
                           (SELECT count(*) FROM network_edges WHERE instance_id=n.id) AS edges
                    FROM network_instances n WHERE n.owner_id=$1 AND n.name=$2
                """, uid, name)

            status, rejected = await create("Broken")
            broken = await entries(OWNER, "Broken")
            if baseline:
                assert status == 200 and rejected["ok"] and (broken[0]["nodes"], broken[0]["edges"]) == (7, 1)
                print("BEFORE: HTTP 200, partial graph persisted (7 nodes, 1 of 6 edges)")
            else:
                assert status == 500 and not broken and "synthetic" not in str(rejected)
                assert (await create("Suppressed"))[0] == 500 and not await entries(OWNER, "Suppressed")
                assert (await create("Not authenticated", uid=None))[0] == 401
                assert (await create("Bad shape", body=["invalid"]))[0] == 400
                assert (await create("Unknown", "unknown"))[0] == 400
                assert not await entries(OWNER, "Unknown")

            async with pool.acquire() as held:
                await held.execute("SELECT pg_advisory_lock(197101)")
                delayed = asyncio.create_task(create("Delayed"))
                try:
                    async with asyncio.timeout(5):
                        while not await held.fetchval(
                            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                            "AND objid=197101 AND NOT granted)"
                        ):
                            await asyncio.sleep(.02)
                    visible = await entries(OWNER, "Delayed")
                    assert bool(visible) == baseline
                    if baseline:
                        assert visible[0]["nodes"] == 7 and visible[0]["edges"] == 0
                finally:
                    await held.execute("SELECT pg_advisory_unlock(197101)")
                status, d = await delayed
                assert status == 200 and (d["nodes"], d["edges"]) == (7, 6)

            timings = []
            for i in range(35):
                start = perf_counter()
                status, d = await create(f"Benchmark {i}")
                timings.append((perf_counter() - start) * 1000)
                assert status == 200 and (d["nodes"], d["edges"]) == (7, 6)
            print(f"Tree HTTP p95={percentile(timings, .95):.2f} ms (35 sequential requests)")
            if not baseline:
                await pool.execute("DROP TRIGGER fixture_edge ON network_edges")
                status, repaired = await create("Broken")
                assert status == 200 and (repaired["nodes"], repaired["edges"]) == (7, 6)
                assert len(await entries(OWNER, "Broken")) == 1 and not await entries(OTHER, "Broken")

                parallel = await asyncio.gather(*(create(f"Parallel {i}", "mesh") for i in range(24)))
                assert all(status == 200 and (row["nodes"], row["edges"]) == (4, 6) for status, row in parallel)
                ids = [row["id"] for _, row in parallel]
                assert len(set(ids)) == 24
                assert not await pool.fetchval("""
                    SELECT count(*) FROM network_edges e JOIN network_nodes a ON a.id=e.source_node_id
                    JOIN network_nodes b ON b.id=e.target_node_id
                    WHERE e.instance_id=ANY($1::int[])
                      AND (a.instance_id<>e.instance_id OR b.instance_id<>e.instance_id)
                """, ids)
                assert (await create("Empty", ""))[1]["nodes"] == 0
                async with client.get(path, headers=auth(OTHER)) as reply:
                    assert reply.status == 200 and (await reply.json())["networks"] == []
                print("AFTER: no partial rows, retry saves all edges, 24/24 independent graphs, owner isolation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--observe-baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn, args.observe_baseline))
