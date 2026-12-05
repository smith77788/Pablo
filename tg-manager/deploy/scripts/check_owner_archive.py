"""Signed export and event-loop responsiveness on a disposable PostgreSQL 16."""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
from pathlib import Path
import resource
import time
import zipfile

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import postgres

OWNER = 38
ROWS = 12_000
PATH = "/api/miniapp/my_data/export"
TOKEN = "1:synthetic-local-archive-test"


def reject_constant(value):
    raise ValueError(value)


async def run(dsn, baseline):
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import mini_app_my_data, owner_data
    from services.mini_app_auth import make_token

    def auth(owner):
        return {"Authorization": "Bearer " + make_token(owner, TOKEN)}

    async with asyncpg.create_pool(dsn, min_size=2, max_size=4) as pool:
        await pool.execute("""
            CREATE TABLE platform_users(user_id bigint PRIMARY KEY, name text);
            INSERT INTO platform_users VALUES (38, 'own'), (39, 'foreign'), (40, 'empty');
            CREATE TABLE events(owner_id bigint, id int, body text, metric double precision);
            CREATE INDEX ON events(owner_id);
            CREATE TABLE keys(owner_id bigint, fixture_credential text);
            INSERT INTO keys VALUES (38, 'ENC:fixture'), (39, 'foreign');
            INSERT INTO events VALUES (39, 999999, 'not-the-other-owner', 1),
                                      (38, 0, 'special', 'NaN');
        """)
        await pool.execute("""
            INSERT INTO events
            SELECT $1, i, string_agg(md5(i::text || ':' || j::text), '' ORDER BY j), i/10.0
            FROM generate_series(1, $2) i CROSS JOIN generate_series(1, 128) j
            GROUP BY i
        """, OWNER, ROWS)
        app = web.Application()
        mini_app_my_data.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            gaps = []

            async def tick():
                while True:
                    start = time.perf_counter()
                    await asyncio.sleep(.005)
                    gaps.append(max(0, time.perf_counter()-start-.005)*1000)

            async def download(owner):
                async with client.get(PATH, headers=auth(owner)) as response:
                    return response.status, dict(response.headers), await response.read()

            async def timed(owner):
                start = time.perf_counter()
                status, headers, blob = await download(owner)
                assert status == 200
                return headers, blob, round((time.perf_counter()-start)*1000, 2)

            async with client.get(PATH) as response:
                assert response.status == 401
            _, empty, empty_ms = await timed(40)
            with zipfile.ZipFile(io.BytesIO(empty)) as zf:
                assert set(zf.namelist()) == {"README.txt", "platform_users.json"}
            ticker = asyncio.create_task(tick())
            try:
                await asyncio.sleep(.010)
                headers, blob, ms = await timed(OWNER)
            finally:
                ticker.cancel()
                await asyncio.gather(ticker, return_exceptions=True)
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                assert zf.testzip() is None
                assert len(zf.namelist()) == len(set(zf.namelist())) == 4
                raw = zf.read("events.json")
                try:
                    events = json.loads(raw, parse_constant=reject_constant)
                except ValueError:
                    assert baseline
                    events = json.loads(raw)
                    strict_json = False
                else:
                    assert not baseline
                    strict_json = True
                assert len(events) == ROWS+1
                assert {e["id"] for e in events} == set(range(ROWS+1))
                assert {e["owner_id"] for e in events} == {OWNER}
                assert json.loads(zf.read("keys.json"))[0]["fixture_credential"] == "<зашифровано>"
                if not baseline:
                    assert next(e for e in events if e["id"] == 0)["metric"] == "nan"
                    assert headers["Cache-Control"] == "private, no-store"
            original = owner_data.scoped_tables

            async def broken(conn, owner_id):
                tables, bots = await original(conn, owner_id)
                if owner_id == 39:
                    # Fail after several entries have already been assembled.
                    tables.append(("fixture_missing_table", "owner_id = $1", owner_id))
                return tables, bots

            owner_data.scoped_tables = broken
            try:
                status, headers, body = await download(39)
                assert status == 500 and not body.startswith(b"PK")
                assert b"fixture_missing_table" not in body
            finally:
                owner_data.scoped_tables = original
            results = await asyncio.gather(*(download(i) for i in [39, 40]*6))
            for i, (status, _, data) in enumerate(results):
                assert status == 200
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    if i % 2:
                        assert "events.json" not in zf.namelist()
                    else:
                        assert [e["owner_id"] for e in json.loads(zf.read("events.json"))] == [39]
            print(json.dumps({
                "rows": ROWS+1, "strict_json": strict_json, "zip_bytes": len(blob),
                "export_ms": ms, "small_export_ms": empty_ms,
                "largest_loop_stall_ms": round(max(gaps), 2), "process_max_rss_kib": rss,
                "isolated_parallel_reads": len(results), "fault_recovery": True,
            }))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    with postgres(args.pg_bin) as dsn:
        asyncio.run(run(dsn, args.baseline))
