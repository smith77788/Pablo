"""Disposable Postgres crash/upgrade rehearsal. No production or Telegram connections."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
from aiohttp import ClientTimeout, web
from aiohttp.test_utils import TestClient, TestServer
from check_crm_read_path import ROOT, postgres

OWNER, OTHER = 301, 302
ROUTE = "/api/miniapp/uch/bulk/rating"


async def run(dsn: str, binaries: Path) -> None:
    db = urlsplit(dsn)
    assert db.hostname == "127.0.0.1" and db.username == "crm_bench" and db.port is not None
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-receipt-restart",
                       "MANAGER_BOT_TOKEN": "1:synthetic-receipt-restart",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import mini_app_uch
    from services.mini_app_auth import make_token

    def auth(uid: int) -> dict:
        return {"Authorization": "Bearer " + make_token(uid, os.environ["BOT_TOKEN"])}

    key, uncommitted, contact = uuid4(), uuid4(), uuid4()
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=8, command_timeout=4, timeout=3)
    stranded = None
    try:
        await pool.execute("CREATE TABLE platform_users(user_id bigint PRIMARY KEY)")
        await pool.execute("INSERT INTO platform_users VALUES (301),(302)")
        await pool.execute((ROOT / "schema_v138.sql").read_text())
        await pool.execute("INSERT INTO unified_contacts(id,owner_id,first_name) VALUES($1,$2,'Fixture')",
                           contact, OWNER)
        state_dir = Path(await pool.fetchval("SHOW data_directory"))
        assert state_dir.name == "data" and state_dir.parent.name.startswith("crm-bench-")

        async def pgctl(*args: str) -> None:
            await asyncio.to_thread(subprocess.run,
                                    [str(binaries / "pg_ctl"), "-D", str(state_dir), *args],
                                    check=True, timeout=20, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.STDOUT)

        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app), timeout=ClientTimeout(total=7)) as client:
            async def post(data: dict, uid=OWNER, expect=200) -> dict:
                async with client.post(ROUTE, json=data, headers=auth(uid)) as res:
                    assert res.status == expect, (res.status, await res.text())
                    if expect == 503:
                        assert res.headers["Retry-After"] == "2" and res.headers["Cache-Control"] == "no-store"
                    return await res.json()

            # The rollback-compatible path does not require the new table.
            base = {"contact_ids": [str(contact)], "rating": 1}
            assert (await post(base))["updated"] == 1
            migration = "\n".join((ROOT / name).read_text() for name in
                                  ("schema_v406_bulk_contact_receipts.sql", "schema_v407_bulk_receipt_history.sql"))
            await pool.execute(migration)
            await pool.execute(migration)
            original = {**base, "rating": 2, "request_id": str(key)}
            assert (await post(original))["updated"] == 1
            assert (await post({**base, "rating": 5}))["updated"] == 1
            check = {**original, "receipt_only": True}

            # Hold a second reservation uncommitted during a real immediate stop.
            stranded = await asyncpg.connect(dsn)
            await stranded.execute("BEGIN")
            await stranded.execute(
                "INSERT INTO bulk_contact_receipts(owner_id,request_id,payload_sha256) VALUES($1,$2,'fixture')",
                OWNER, uncommitted,
            )
            started = time.perf_counter()
            await pgctl("-m", "immediate", "-w", "-t", "10", "stop")
            await post(check, expect=503)
            await post({**base, "rating": 3, "request_id": str(uuid4())}, expect=503)
            await pgctl("-l", str(state_dir.parent / "restart.log"), "-o",
                        f"-h 127.0.0.1 -p {db.port} -c unix_socket_directories=''",
                        "-w", "-t", "12", "start")

            got = None
            for _ in range(20):
                async with client.post(ROUTE, json=check, headers=auth(OWNER)) as res:
                    if res.status == 200:
                        got = await res.json()
                        break
                    assert res.status == 503, (res.status, await res.text())
                await asyncio.sleep(0.05)
            recovery_ms = (time.perf_counter() - started) * 1000
            assert got == {"updated": 1, "unavailable": 0, "unchanged": 0, "replayed": True}
            assert await pool.fetchval("SELECT user_rating FROM unified_contacts WHERE id=$1", contact) == 5
            assert not await pool.fetchval("SELECT 1 FROM bulk_contact_receipts WHERE request_id=$1", uncommitted)
            await post(check, uid=OTHER, expect=404)

            times = []
            for _ in range(32):
                start = time.perf_counter()
                assert await post(check) == got
                times.append((time.perf_counter() - start) * 1000)
            assert (await post({**base, "rating": 4}))["updated"] == 1
            assert await post(check) == got
            assert await pool.fetchval("SELECT user_rating FROM unified_contacts WHERE id=$1", contact) == 4
            print(json.dumps({"recovery_including_two_unavailable_requests_ms": round(recovery_ms, 2),
                              "post_recovery_receipt_p50_ms": round(statistics.median(times), 2),
                              "receipt_samples": len(times), "committed_receipt_kept": True,
                              "uncommitted_reservation_discarded": True,
                              "other_owner_receipt": 404, "legacy_write_works": True}))
    finally:
        if stranded is not None:
            await stranded.close()
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.pg_bin.resolve()
    with postgres(binaries) as fixture_dsn:
        asyncio.run(run(fixture_dsn, binaries))
