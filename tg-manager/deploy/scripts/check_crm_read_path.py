"""Compare authorized CRM GETs on disposable PostgreSQL, no production data."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import statistics
import subprocess
import sys
import tempfile
import time

import asyncpg
from aiohttp import TCPConnector, web
from aiohttp.test_utils import TestClient, TestServer

from check_release_transition import free_port

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
OWNER = 301
ROWS = 5_000
USERS = 24
REQUESTS = 144
CARD = "/api/miniapp/uch/contacts/"
LIST = "/api/miniapp/crm/contacts"


@contextmanager
def postgres(bin_dir: Path):
    with tempfile.TemporaryDirectory(prefix="crm-bench-") as folder:
        tmp = Path(folder)
        data = tmp / "data"
        password = secrets.token_urlsafe(24)
        pwfile = tmp / "pw"
        pwfile.touch(mode=0o600)
        pwfile.write_text(password + "\n")
        port = free_port()

        def pg(cmd, *args, check=True):
            subprocess.run([str(bin_dir / cmd), *args], check=check, timeout=25,
                           stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

        pg("initdb", "-D", str(data), "-A", "scram-sha-256", "-U", "crm_bench",
           f"--pwfile={pwfile}", "--no-locale", "--no-sync")
        pwfile.unlink()
        try:
            pg("pg_ctl", "-D", str(data), "-l", str(tmp / "pg.log"),
               "-o", f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
               "-w", "-t", "15", "start")
            yield f"postgresql://crm_bench:{password}@127.0.0.1:{port}/postgres"
        finally:
            pg("pg_ctl", "-D", str(data), "-m", "fast", "-w", "-t", "10", "stop", check=False)


class CountedPool:
    def __init__(self, pool):
        self.pool = pool
        self.counts = Counter()

    def __getattr__(self, name):
        func = getattr(self.pool, name)
        if name not in {"fetch", "fetchrow", "fetchval"}:
            return func

        async def counted(*args, **kwargs):
            self.counts[name] += 1
            return await func(*args, **kwargs)
        return counted


def percentile(values, f):
    return sorted(values)[min(int(len(values)*f), len(values)-1)]


async def measure(client, paths, headers, pool):
    limit = asyncio.Semaphore(USERS)
    pool.counts.clear()

    async def get(path):
        async with limit:
            t0 = time.perf_counter()
            async with client.get(path, headers=headers) as response:
                body = await response.read()
                assert response.status == 200, (response.status, body)
            return (time.perf_counter()-t0)*1000, len(body)

    rows = await asyncio.gather(*[get(paths[i % len(paths)]) for i in range(REQUESTS)])
    times = [x[0] for x in rows]
    return {"p50_ms": round(statistics.median(times), 2),
            "p95_ms": round(percentile(times, .95), 2),
            "mean_bytes": round(statistics.mean(x[1] for x in rows)),
            "sql_per_request": sum(pool.counts.values()) / len(rows)}


async def run(dsn):
    # Force a fixture-only identity and suppress any inherited .env.
    os.environ.update({"PYTHON_DOTENV_DISABLED":"1", "DATABASE_URL":dsn,
                       "BOT_TOKEN":"1:synthetic-local-crm-benchmark",
                       "MANAGER_BOT_TOKEN":"1:synthetic-local-crm-benchmark",
                       "TG_API_ID":"1", "TG_API_HASH":"fixture"})
    from services import mini_app_broadcast, mini_app_uch
    from services.mini_app_auth import make_token
    owner = {"Authorization": "Bearer "+make_token(OWNER, os.environ["BOT_TOKEN"])}
    outsider = {"Authorization": "Bearer "+make_token(OWNER+1, os.environ["BOT_TOKEN"])}
    pool = await asyncpg.create_pool(dsn, min_size=6, max_size=6)
    counted = CountedPool(pool)
    try:
        await pool.execute((ROOT/"schema_v138.sql").read_text())
        await pool.execute("""
            INSERT INTO unified_contacts(owner_id, first_name, last_name, username, phones,
                emails, tags, notes, custom_fields, discovered_at)
            SELECT $1,'Имя '||g,'Фамилия '||g,'crm_'||g,jsonb_build_array('+38000'||g),
                jsonb_build_array(g||'@example.test'), ARRAY['demo','group-'||(g%8)],
                'Заметка '||g, jsonb_build_object('crm_client', g%2=0, 'large_field', repeat(md5(g::text),250)),
                now() - g * interval '1 second'
            FROM generate_series(1,$2) g
        """, OWNER, ROWS)
        ids = [str(r["id"]) for r in await pool.fetch(
            "SELECT id FROM unified_contacts WHERE owner_id=$1 ORDER BY discovered_at DESC LIMIT 96", OWNER)]
        await pool.execute("""
            INSERT INTO contact_history(contact_id, owner_id, action, new_value)
            SELECT contacts.id, $1, 'edit', repeat(md5(g::text),30)
            FROM (SELECT id FROM unified_contacts WHERE owner_id=$1
                  ORDER BY discovered_at DESC LIMIT 96) contacts CROSS JOIN generate_series(1,50) g
        """, OWNER)
        await pool.execute("ANALYZE unified_contacts; ANALYZE contact_history")
        app = web.Application()
        mini_app_broadcast.setup_routes(app, counted)
        mini_app_uch.setup_routes(app, counted)
        async with TestClient(TestServer(app), connector=TCPConnector(limit=USERS)) as client:
            detail = CARD+ids[0]
            async with client.get(LIST+"?offset=0", headers=owner) as response:
                result = await response.json()
                assert response.status == 200 and result["total"] == ROWS
                assert len(result["contacts"]) == 50
            for query in ("offset=50", "q=Имя", "tag=demo"):
                async with client.get(LIST+"?"+query, headers=owner) as a, \
                           client.get(LIST+"?"+query+"&facets=0", headers=owner) as b:
                    assert a.status == b.status == 200
                    full_list, lean_list = await a.json(), await b.json()
                    assert full_list.pop("all_tags")
                    assert full_list == lean_list
            async with client.get(detail, headers=owner) as a, client.get(detail+"?view=crm-card", headers=owner) as b:
                assert a.status == b.status == 200
                full, thin = await a.json(), await b.json()
                assert len(full["history"]) == 50
                assert set(thin) == {"contact"} and set(thin["contact"]) == {
                    "id","first_name","last_name","username","company","position","phones","emails","tags","notes","updated_at"}
                assert all(full["contact"][k] == val for k, val in thin["contact"].items())
            for path, headers, status in (
                (detail+"?view=crm-card", outsider, 404),
                (detail+"?view=crm-card", {}, 401),
                (CARD+"invalid?view=crm-card", owner, 404),
            ):
                async with client.get(path, headers=headers) as res:
                    assert res.status == status, (path, status, res.status, await res.text())
            paths = [f"{LIST}?offset={i}" for i in (0,50,100,150)]
            modes = [
                ("list_before", client, paths),
                ("list_after", client, [p+"&facets=0" for p in paths]),
                ("card_before", client, [CARD+cid for cid in ids]),
                ("card_after", client, [CARD+cid+"?view=crm-card" for cid in ids]),
            ]
            for _, client, sample in modes:
                await measure(client, sample, owner, counted)
            results = {name: [] for name, _, _ in modes}
            for modes_in_order in [modes, modes[::-1], modes]:
                for name, client, sample in modes_in_order:
                    results[name].append(await measure(client, sample, owner, counted))
            for name, runs in results.items():
                print(name, json.dumps({k: statistics.median(r[k] for r in runs) for k in runs[0]}))
            assert all(run["sql_per_request"] == 3 for run in results["list_before"])
            assert all(run["sql_per_request"] == 2 for run in results["list_after"])
            assert all(run["sql_per_request"] == 1 for run in results["card_after"])
            assert all(run["sql_per_request"] == 4 for run in results["card_before"])
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
