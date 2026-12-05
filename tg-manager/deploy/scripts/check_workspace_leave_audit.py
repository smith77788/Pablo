"""Exercise Mini App leave/delete races with a disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import asyncpg
from aiohttp import TCPConnector, web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

OWNER, MEMBER, OUTSIDER = 301, 302, 303


async def run(dsn):
    os.environ.update({
        "PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
        "BOT_TOKEN": "1:synthetic-local-workspace-leave",
        "MANAGER_BOT_TOKEN": "1:synthetic-local-workspace-leave",
        "TG_API_ID": "1", "TG_API_HASH": "fixture",
    })
    from services import mini_app_workspace
    from services.mini_app_auth import make_token

    pool = await asyncpg.create_pool(dsn, min_size=6, max_size=6)
    try:
        await pool.execute("""
            CREATE TABLE platform_users (user_id bigint PRIMARY KEY, username text, first_name text);
            INSERT INTO platform_users(user_id) VALUES (301), (302), (303);
        """)
        await pool.execute((ROOT / "schema_v52.sql").read_text())
        audit_schema = (ROOT / "schema_v41.sql").read_text()
        table_start = audit_schema.index("CREATE TABLE IF NOT EXISTS operation_audit (")
        table_end = audit_schema.index("CREATE INDEX", table_start)
        await pool.execute(audit_schema[table_start:table_end])
        app = web.Application()
        mini_app_workspace.setup_routes(app, pool)
        async with TestClient(TestServer(app), connector=TCPConnector(limit=24)) as client:
            async def delete(ws, uid):
                headers = {"Authorization": "Bearer " + make_token(uid, os.environ["BOT_TOKEN"])}
                async with client.delete(f"/api/miniapp/workspace/{ws}", headers=headers) as res:
                    await res.read()
                    return res.status

            async def seed():
                ws = await pool.fetchval(
                    "INSERT INTO workspaces(owner_id,name) VALUES($1,'fixture') RETURNING id", OWNER)
                await pool.executemany(
                    "INSERT INTO workspace_members(workspace_id,user_id,role) VALUES($1,$2,$3)",
                    [(ws, OWNER, "owner"), (ws, MEMBER, "member")])
                return ws

            async def count(sql, *params):
                return await pool.fetchval(f"SELECT count(*) FROM {sql}", *params)

            ws = await seed()
            assert await delete(ws, OUTSIDER) == 404
            assert await count("operation_audit") == 0
            assert await count("workspace_members WHERE workspace_id=$1", ws) == 2
            assert sorted(await asyncio.gather(*(delete(ws, MEMBER) for _ in range(24)))) == [200] + [404] * 23
            assert await count("workspaces WHERE id=$1", ws) == 1
            assert await count("workspace_members WHERE workspace_id=$1 AND role='owner'", ws) == 1
            assert await count("operation_audit WHERE action='workspace_member_leave' AND owner_id=$1", MEMBER) == 1

            await pool.execute("""
                ALTER TABLE operation_audit ADD CONSTRAINT fixture_reject_owner_delete
                CHECK (action<>'workspace_delete') NOT VALID
            """)
            assert await delete(ws, OWNER) == 500
            assert await count("workspaces WHERE id=$1", ws) == 1
            assert await count("workspace_members WHERE workspace_id=$1", ws) == 1
            assert await count("operation_audit WHERE action='workspace_delete'") == 0
            await pool.execute("ALTER TABLE operation_audit DROP CONSTRAINT fixture_reject_owner_delete")
            assert sorted(await asyncio.gather(*(delete(ws, OWNER) for _ in range(24)))) == [200] + [404] * 23
            assert await count("workspaces WHERE id=$1", ws) == 0
            assert await count("workspace_members WHERE workspace_id=$1", ws) == 0
            assert await count("operation_audit WHERE action='workspace_delete' AND owner_id=$1", OWNER) == 1

            ws = await seed()
            status_owner, status_member = await asyncio.gather(delete(ws, OWNER), delete(ws, MEMBER))
            assert status_owner == 200 and status_member in (200, 404)
            assert await count("workspaces WHERE id=$1", ws) == 0
            assert await count("workspace_members WHERE workspace_id=$1", ws) == 0
            assert await count("operation_audit WHERE action='workspace_delete' AND target=$1", f"ws:{ws}") == 1
            assert await count("operation_audit WHERE action='workspace_member_leave' AND target=$1",
                               f"ws:{ws} user:{MEMBER}") == int(status_member == 200)
            print("OK: one leave and one owner delete per 24 concurrent attempts, owner/member race,"
                  " no exterior access, and rollback on audit failure")
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    opts = parser.parse_args()
    with postgres(opts.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
