"""Exercise one-person workspace join and audit on disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import asyncpg
from aiohttp import TCPConnector, web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

OWNER, ADMIN, MEMBER, OTHER = 301, 302, 303, 304
TOKEN = "1:synthetic-local-workspace-join"


async def run(dsn: str) -> None:
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DATABASE_URL=dsn, BOT_TOKEN=TOKEN,
                      MANAGER_BOT_TOKEN=TOKEN, TG_API_ID="1", TG_API_HASH="fixture")
    from services import mini_app_workspace
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=6, max_size=6) as pool:
        await pool.execute("""
            CREATE TABLE platform_users (user_id bigint PRIMARY KEY, username text, first_name text);
            INSERT INTO platform_users(user_id) VALUES (301), (302), (303), (304);
        """)
        await pool.execute((ROOT / "schema_v52.sql").read_text())
        schema = (ROOT / "schema_v41.sql").read_text()
        start = schema.index("CREATE TABLE IF NOT EXISTS operation_audit (")
        await pool.execute(schema[start:schema.index("CREATE INDEX", start)])
        ws = await pool.fetchval("INSERT INTO workspaces(owner_id,name) VALUES($1,'fixture') RETURNING id", OWNER)
        await pool.executemany(
            "INSERT INTO workspace_members(workspace_id,user_id,role) VALUES($1,$2,$3)",
            [(ws, OWNER, "owner"), (ws, ADMIN, "admin")],
        )

        async def code(name, *, uses=1, expired=False):
            await pool.execute("""
                INSERT INTO workspace_invites(workspace_id,invite_code,created_by,uses_left,expires_at)
                VALUES($1,$2,$3,$4,now()+make_interval(hours => $5))
            """, ws, name, ADMIN, uses, -1 if expired else 1)

        async def uses(name):
            return await pool.fetchval("SELECT uses_left FROM workspace_invites WHERE invite_code=$1", name)

        async def role(uid):
            return await pool.fetchval("SELECT role FROM workspace_members WHERE workspace_id=$1 AND user_id=$2", ws, uid)

        class SwitchablePool:
            unavailable = False

            def acquire(self):
                if self.unavailable:
                    raise asyncpg.CannotConnectNowError("fixture")
                return pool.acquire()

        route_pool = SwitchablePool()
        app = web.Application()
        mini_app_workspace.setup_routes(app, route_pool)
        async with TestClient(TestServer(app), connector=TCPConnector(limit=24)) as client:
            async def send(body, uid=MEMBER):
                headers = {} if uid is None else {"Authorization": "Bearer " + make_token(uid, TOKEN)}
                async with client.post("/api/miniapp/workspace/join", headers=headers,
                                       json=body) as res:
                    result = await res.json()
                    if res.status == 200:
                        assert result["ws_id"] == ws
                    if res.status == 503:
                        assert res.headers["Retry-After"] == "2"
                        assert res.headers["Cache-Control"] == "no-store"
                    return res.status

            async def join(name, uid=MEMBER):
                return await send({"code": name}, uid)

            await code("one-seat")
            assert await send(["one-seat"]) == 400
            route_pool.unavailable = True
            assert await join("one-seat") == 503
            route_pool.unavailable = False
            assert await uses("one-seat") == 1 and await role(MEMBER) is None
            assert await join("one-seat", None) == 401
            statuses = await asyncio.gather(*(join("one-seat") for _ in range(24)))
            assert statuses == [200] * 24, statuses
            assert await uses("one-seat") == 0
            assert await role(MEMBER) == "member"
            assert await join("one-seat", OTHER) == 404
            assert await role(OTHER) is None
            events = await pool.fetch("SELECT owner_id,target FROM operation_audit WHERE action='workspace_member_join'")
            assert [tuple(row) for row in events] == [(OWNER, f"ws:{ws} user:{MEMBER}")]

            await code("two-seats", uses=2)
            await code("different-code", uses=2)
            assert await asyncio.gather(join("two-seats", OTHER), join("different-code", OTHER)) == [200, 200]
            assert await uses("two-seats") + await uses("different-code") == 3
            assert await role(OTHER) == "member"
            assert await pool.fetchval("SELECT count(*) FROM operation_audit WHERE action='workspace_member_join'") == 2

            await code("expired", expired=True)
            assert await join("expired") == 404
            await code("inactive")
            await pool.execute("UPDATE workspaces SET is_active=false WHERE id=$1", ws)
            assert await join("inactive") == 404
            assert await uses("inactive") == 1
            await pool.execute("UPDATE workspaces SET is_active=true WHERE id=$1", ws)

            await pool.execute("DELETE FROM workspace_members WHERE workspace_id=$1 AND user_id=$2", ws, OTHER)
            await code("audit-failure")
            await pool.execute("""
                ALTER TABLE operation_audit ADD CONSTRAINT fixture_fails_admission_audit
                CHECK (action<>'workspace_member_join') NOT VALID
            """)
            assert await join("audit-failure", OTHER) == 500
            assert await role(OTHER) is None and await uses("audit-failure") == 1
            await pool.execute("ALTER TABLE operation_audit DROP CONSTRAINT fixture_fails_admission_audit")
            assert await join("audit-failure", OTHER) == 200
            assert await role(OTHER) == "member" and await uses("audit-failure") == 0
            assert await join("one-seat", OWNER) == 200 and await role(OWNER) == "owner"
            assert await pool.fetchval("SELECT count(*) FROM operation_audit WHERE action='workspace_member_join'") == 3
    print("OK: 24 repeats, one membership and audit, concurrent codes, expiry, inactive space and audit rollback")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
