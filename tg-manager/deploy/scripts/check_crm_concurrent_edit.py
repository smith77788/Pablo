"""Two editors of one fixture CRM card; loopback HTTP and disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

OWNER, OTHER = 301, 302


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED":"1", "DATABASE_URL":dsn,
                       "BOT_TOKEN":"1:synthetic-local-crm-concurrent-edit",
                       "MANAGER_BOT_TOKEN":"1:synthetic-local-crm-concurrent-edit",
                       "TG_API_ID":"1", "TG_API_HASH":"fixture"})
    from services import mini_app_uch
    from services.mini_app_auth import make_token

    def auth(uid):
        return {"Authorization": "Bearer "+make_token(uid, os.environ["BOT_TOKEN"])}

    pool = await asyncpg.create_pool(dsn, min_size=2, max_size=6)
    try:
        await pool.execute((ROOT / "schema_v138.sql").read_text())
        await pool.execute((ROOT / "schema_v148.sql").read_text())
        contact_id = await pool.fetchval(
            "INSERT INTO unified_contacts(owner_id, first_name, notes) VALUES($1,'Fixture','Initial') RETURNING id",
            OWNER,
        )
        path = f"/api/miniapp/uch/contacts/{contact_id}"
        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def read():
                async with client.get(path+"?view=crm-card", headers=auth(OWNER)) as res:
                    assert res.status == 200
                    return (await res.json())["contact"]

            async def write(body, uid=OWNER):
                async with client.post(path, headers=auth(uid), json=body) as res:
                    return res.status, await res.json()

            initial = await read()
            v = initial["updated_at"]
            bodies = [{"notes": note, "expected_updated_at": v} for note in ("First change","Second change")]
            outcomes = await asyncio.gather(*[write(b) for b in bodies])
            assert sorted(s for s, _ in outcomes) == [200, 409], outcomes
            winner = next(i for i, (s, _) in enumerate(outcomes) if s == 200)
            loser = 1-winner
            current = await read()
            assert current["notes"] == bodies[winner]["notes"]
            assert current["updated_at"] != v
            assert (await write(bodies[loser]))[0] == 409
            assert (await write({**bodies[loser], "expected_updated_at":current["updated_at"]}, uid=OTHER))[0] == 404
            assert (await write({**bodies[loser], "expected_updated_at":"invalid"}))[0] == 400
            assert await pool.fetchval("SELECT count(*) FROM contact_history WHERE contact_id=$1", contact_id) == 1
            assert await pool.fetchval("SELECT count(*) FROM contact_versions WHERE contact_id=$1", contact_id) == 1
            status, confirmed = await write({**bodies[loser], "expected_updated_at":current["updated_at"]})
            assert status == 200
            assert (await read())["notes"] == bodies[loser]["notes"]
            assert confirmed["updated_at"] != current["updated_at"]
            assert (await write({"company":"Legacy client"}))[0] == 200
            assert (await read())["company"] == "Legacy client"
            print("OK: one edit wins, stale edit rejected, no duplicate history, explicit retry and legacy save")
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    opts = parser.parse_args()
    with postgres(opts.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
