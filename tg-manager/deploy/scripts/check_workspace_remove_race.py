"""Exercise Mini App participant removal races with a disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import asyncpg
from aiohttp import TCPConnector, web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

OWNER, MEMBER, OUTSIDER, ADMIN = 301, 302, 303, 304


async def run(dsn):
    os.environ.update({
        "PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
        "BOT_TOKEN": "1:synthetic-local-workspace-remove",
        "MANAGER_BOT_TOKEN": "1:synthetic-local-workspace-remove",
        "TG_API_ID": "1", "TG_API_HASH": "fixture",
    })
    from services import mini_app_workspace
    from services.mini_app_auth import make_token

    pool = await asyncpg.create_pool(dsn, min_size=6, max_size=6,
                                     server_settings={'application_name': 'workspace-remove-fixture'})
    try:
        await pool.execute("""
            CREATE TABLE platform_users (user_id bigint PRIMARY KEY, username text, first_name text);
            INSERT INTO platform_users(user_id) VALUES (301), (302), (303), (304);
        """)
        await pool.execute((ROOT / "schema_v52.sql").read_text())
        audit_schema = (ROOT / "schema_v41.sql").read_text()
        table_start = audit_schema.index("CREATE TABLE IF NOT EXISTS operation_audit (")
        table_end = audit_schema.index("CREATE INDEX", table_start)
        await pool.execute(audit_schema[table_start:table_end])
        app = web.Application()
        mini_app_workspace.setup_routes(app, pool)
        async with TestClient(TestServer(app), connector=TCPConnector(limit=24)) as client:
            async def remove(ws, actor, target=MEMBER):
                headers = {"Authorization": "Bearer " + make_token(actor, os.environ["BOT_TOKEN"])}
                async with client.delete(f"/api/miniapp/workspace/{ws}/member/{target}",
                                         headers=headers) as res:
                    await res.read()
                    return res.status

            async def seed():
                ws = await pool.fetchval(
                    "INSERT INTO workspaces(owner_id,name) VALUES($1,'fixture') RETURNING id", OWNER)
                await pool.executemany(
                    "INSERT INTO workspace_members(workspace_id,user_id,role) VALUES($1,$2,$3)",
                    [(ws, OWNER, "owner"), (ws, MEMBER, "member"), (ws, ADMIN, "admin")])
                return ws

            async def audit(ws):
                rows = await pool.fetch(
                    "SELECT owner_id, action FROM operation_audit WHERE target=$1 ORDER BY action",
                    f"ws:{ws} user:{MEMBER}",
                )
                return [(row["owner_id"], row["action"]) for row in rows]

            ws = await seed()
            assert await remove(ws, OUTSIDER) == 403
            assert await remove(ws, MEMBER, ADMIN) == 403
            assert await remove(ws, ADMIN, OWNER) == 400
            assert await remove(ws, ADMIN, ADMIN) == 400
            assert await pool.fetchval("SELECT count(*) FROM operation_audit") == 0
            assert await pool.fetchval(
                "SELECT count(*) FROM workspace_members WHERE workspace_id=$1", ws) == 3

            # Hold the target row until both authorized HTTP requests are in
            # flight. Before the fix both DELETEs waited here and both returned
            # 200; now the later request waits on the workspace or member row.
            async with pool.acquire() as blocker:
                async with blocker.transaction():
                    await blocker.fetchval(
                        "SELECT id FROM workspace_members WHERE workspace_id=$1 "
                        "AND user_id=$2 FOR UPDATE", ws, MEMBER)
                    attempts = asyncio.gather(remove(ws, OWNER), remove(ws, OWNER))
                    async with asyncio.timeout(10):
                        while await pool.fetchval("""
                            SELECT count(*) FROM pg_stat_activity
                            WHERE application_name='workspace-remove-fixture'
                              AND wait_event_type='Lock'
                        """) < 2:
                            await asyncio.sleep(0.01)
            assert sorted(await attempts) == [200, 404]
            assert await audit(ws) == [(MEMBER, "workspace_member_leave"),
                                       (OWNER, "workspace_member_remove")]
            assert not await pool.fetchval(
                "SELECT EXISTS(SELECT 1 FROM workspace_members WHERE workspace_id=$1 AND user_id=$2)",
                ws, MEMBER)

            ws = await seed()
            await pool.execute("""
                ALTER TABLE operation_audit ADD CONSTRAINT fixture_reject_remove
                CHECK (action<>'workspace_member_remove') NOT VALID
            """)
            assert await remove(ws, ADMIN) == 500
            assert not await audit(ws)
            assert await pool.fetchval(
                "SELECT count(*) FROM workspace_members WHERE workspace_id=$1", ws) == 3
            await pool.execute("ALTER TABLE operation_audit DROP CONSTRAINT fixture_reject_remove")
            assert await remove(ws, ADMIN) == 200
            assert await audit(ws) == [(MEMBER, "workspace_member_leave"),
                                       (ADMIN, "workspace_member_remove")]
            ws = await seed()

            async def leave():
                headers = {"Authorization": "Bearer " + make_token(MEMBER, os.environ["BOT_TOKEN"])}
                async with client.delete(f"/api/miniapp/workspace/{ws}", headers=headers) as res:
                    await res.read()
                    return res.status

            removal, departure = await asyncio.gather(remove(ws, ADMIN), leave())
            assert sorted((removal, departure)) == [200, 404]
            expected_audit = [(MEMBER, "workspace_member_leave")]
            if removal == 200:
                expected_audit.append((ADMIN, "workspace_member_remove"))
            assert await audit(ws) == expected_audit
            print("OK: one success for removal races, role boundaries hold, and audit failure rolls back")
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    opts = parser.parse_args()
    with postgres(opts.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
