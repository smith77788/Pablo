"""Compare workspace detail over loopback HTTP with a disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import statistics

import asyncpg
from aiohttp import TCPConnector, web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import CountedPool, ROOT, USERS, measure, postgres

OWNER, MEMBER, OUTSIDER = 301, 302, 999
WORKSPACES, MEMBERS = 150, 20


async def run(dsn, previous):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-local-workspace-bench",
                       "MANAGER_BOT_TOKEN": "1:synthetic-local-workspace-bench",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import mini_app_workspace
    from services.mini_app_auth import make_token

    def auth(uid):
        return {"Authorization": "Bearer " + make_token(uid, os.environ["BOT_TOKEN"])}

    spec = importlib.util.spec_from_file_location("old_workspace_routes", previous)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    pool = await asyncpg.create_pool(dsn, min_size=6, max_size=6)
    counted = CountedPool(pool)
    try:
        await pool.execute("""
            CREATE TABLE platform_users (
                user_id bigint PRIMARY KEY, username text, first_name text
            );
            INSERT INTO platform_users
                SELECT g, 'fixture_'||g, 'Участник '||g FROM generate_series(301,320) g;
        """)
        await pool.execute((ROOT / "schema_v52.sql").read_text())
        await pool.execute("""
            INSERT INTO workspaces(owner_id,name,description,created_at)
            SELECT $1, 'Пространство '||n, 'Стенд', now()-n*interval '1 day'
            FROM generate_series(1,$2) n
        """, OWNER, WORKSPACES)
        await pool.execute("""
            INSERT INTO workspace_members(workspace_id,user_id,role,joined_at)
            SELECT w.id,u.user_id,
                   CASE WHEN u.user_id=$1 THEN 'owner'
                        WHEN u.user_id=$2 THEN 'viewer' ELSE 'member' END,
                   now()+(u.user_id-$1)*interval '1 second'
            FROM workspaces w CROSS JOIN platform_users u
        """, OWNER, MEMBER)
        await pool.execute("""
            INSERT INTO workspace_invites(workspace_id,invite_code,created_by,uses_left,expires_at)
            SELECT id,'active-'||id,$1::bigint,2,now()+interval '1 day' FROM workspaces
            UNION ALL SELECT id,'expired-'||id,$1,2,now()-interval '1 day' FROM workspaces
            UNION ALL SELECT id,'spent-'||id,$1,0,now()+interval '1 day' FROM workspaces
            UNION ALL SELECT id,'legacy-'||id,$1,1,NULL FROM workspaces
        """, OWNER)
        ids = await pool.fetch("SELECT id FROM workspaces ORDER BY id")
        paths = [f"/api/miniapp/workspace/{row['id']}" for row in ids]
        old_app, new_app = web.Application(), web.Application()
        baseline.setup_routes(old_app, counted)
        mini_app_workspace.setup_routes(new_app, counted)
        async with TestClient(TestServer(old_app), connector=TCPConnector(limit=USERS)) as old, \
                   TestClient(TestServer(new_app), connector=TCPConnector(limit=USERS)) as new:
            async def read(client, path, who=OWNER, status=200):
                headers = auth(who) if who is not None else {}
                async with client.get(path, headers=headers) as response:
                    assert response.status == status, (path, status, response.status, await response.text())
                    return await response.json()

            first = paths[0]
            for who, role in ((OWNER, "owner"), (MEMBER, "viewer")):
                old_body, new_body = await read(old, first, who), await read(new, first, who)
                assert new_body == old_body
                assert new_body["my_role"] == role
                assert new_body["can_invite"] is (who == OWNER)
                assert new_body["live_invites"] == 2
                assert len(new_body["members"]) == MEMBERS
                assert [m["role"] for m in new_body["members"] if m["is_me"]] == [role]
            await read(new, first, OUTSIDER, 404)
            await read(new, first, None, 401)
            await read(new, "/api/miniapp/workspace/9223372036854775808", OWNER, 400)

            # Remove one viewer's membership in the fixture, then probe owner
            # and the former viewer in parallel through the same endpoint.
            await pool.execute("DELETE FROM workspace_members WHERE workspace_id=$1 AND user_id=$2",
                               ids[0]["id"], MEMBER)
            await asyncio.gather(*[
                read(new, first, OWNER if n % 2 else MEMBER, 200 if n % 2 else 404)
                for n in range(24)
            ])
            await pool.execute("UPDATE workspaces SET is_active=FALSE WHERE id=$1", ids[0]["id"])
            await read(new, first, OWNER, 404)
            scope = paths[1:]
            modes = [("before", old), ("after", new)]
            for _, client in modes:
                await measure(client, scope, auth(OWNER), counted)
            results = {name: [] for name, _ in modes}
            for order in [modes, modes[::-1], modes]:
                for name, client in order:
                    results[name].append(await measure(client, scope, auth(OWNER), counted))
            for name, runs in results.items():
                print(name, json.dumps({k: statistics.median(r[k] for r in runs) for k in runs[0]}))
            assert all(run["sql_per_request"] == 5 for run in results["before"])
            assert all(run["sql_per_request"] == 1 for run in results["after"])
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--previous-workspace", required=True, type=Path,
                        help="mini_app_workspace.py from the baseline revision")
    opts = parser.parse_args()
    with postgres(opts.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn, opts.previous_workspace.resolve(strict=True)))
