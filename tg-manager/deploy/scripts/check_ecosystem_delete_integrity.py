"""Exercise ecosystem deletion through HTTP on disposable PostgreSQL."""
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
    token = "1:synthetic-ecosystem-delete"
    os.environ.update({
        "PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
        "BOT_TOKEN": token, "MANAGER_BOT_TOKEN": token,
        "TG_API_ID": "1", "TG_API_HASH": "fixture",
    })
    from services import mini_app_networks
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=5, max_size=5, server_settings={
        "application_name": "ecosystem-delete-fixture",
    }) as pool:
        await pool.execute((ROOT / "schema_v67.sql").read_text())
        audit_schema = (ROOT / "schema_v41.sql").read_text()
        start = audit_schema.index("CREATE TABLE IF NOT EXISTS operation_audit (")
        await pool.execute(audit_schema[start:audit_schema.index("CREATE INDEX", start)])
        app = web.Application()
        mini_app_networks.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def remove(eco, actor=OWNER):
                headers = {"Authorization": "Bearer " + make_token(actor, token)} if actor else {}
                async with client.delete(f"/api/miniapp/ecosystem/{eco}", headers=headers) as res:
                    return res.status, await res.json()

            async def seed():
                eco = await pool.fetchval(
                    "INSERT INTO ecosystems(owner_id,name) VALUES($1,'fixture') RETURNING id",
                    OWNER,
                )
                await pool.execute("""
                    INSERT INTO ecosystem_members(ecosystem_id,owner_id,object_type,object_id)
                    VALUES($1,$2,'bot',501)
                """, eco, OWNER)
                return eco

            async def snapshot(eco):
                return tuple(await pool.fetchrow("""
                    SELECT (SELECT count(*) FROM ecosystems WHERE id=$1),
                           (SELECT count(*) FROM ecosystem_members WHERE ecosystem_id=$1),
                           (SELECT count(*) FROM operation_audit
                            WHERE action='ecosystem_delete' AND target=$2)
                """, eco, str(eco)))

            eco = await seed()
            assert (await remove(eco, None))[0] == 401
            assert (await remove("bad"))[0] == 400
            assert (await remove(2**63))[0] == 400
            assert (await remove(eco, OTHER)) == (await remove(eco + 1))  # indistinguishable
            assert (await remove(eco, OTHER))[0] == 404
            assert await snapshot(eco) == (1, 1, 0)
            assert await pool.fetchval("SELECT count(*) FROM operation_audit") == 0

            async with pool.acquire() as blocker:
                async with blocker.transaction():
                    await blocker.fetchval("SELECT id FROM ecosystems WHERE id=$1 FOR UPDATE", eco)
                    attempts = asyncio.gather(remove(eco), remove(eco))
                    async with asyncio.timeout(10):
                        while await pool.fetchval("""
                            SELECT count(*) FROM pg_stat_activity
                            WHERE application_name='ecosystem-delete-fixture' AND wait_event_type='Lock'
                        """) < 2:
                            await asyncio.sleep(0.01)
            assert sorted(status for status, _ in await attempts) == [200, 404]
            assert await snapshot(eco) == (0, 0, 1)
            assert tuple(await pool.fetchrow(
                "SELECT owner_id,target,result FROM operation_audit"
            )) == (OWNER, str(eco), "success")

            eco = await seed()
            await pool.execute("""
                ALTER TABLE operation_audit ADD CONSTRAINT fixture_reject_ecosystem_delete
                CHECK (action<>'ecosystem_delete') NOT VALID
            """)
            assert (await remove(eco))[0] == 500
            assert await snapshot(eco) == (1, 1, 0)
            await pool.execute("ALTER TABLE operation_audit DROP CONSTRAINT fixture_reject_ecosystem_delete")
            assert (await remove(eco))[0] == 200
            assert await snapshot(eco) == (0, 0, 1)

    print("OK: owner scope, one delete/receipt per concurrent race, membership cascade, audit rollback")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    options = parser.parse_args()
    with postgres(options.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
