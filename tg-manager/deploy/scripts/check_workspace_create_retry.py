"""Replay workspace creation over loopback against a disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import uuid

import asyncpg
from aiohttp import TCPConnector, web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

OWNER, OTHER = 301, 302


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-local-workspace-create",
                       "MANAGER_BOT_TOKEN": "1:synthetic-local-workspace-create",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import mini_app_workspace
    from services.mini_app_auth import make_token

    def auth(uid):
        return {"Authorization": "Bearer " + make_token(uid, os.environ["BOT_TOKEN"])}

    pool = await asyncpg.create_pool(dsn, min_size=6, max_size=6)
    try:
        await pool.execute("""
            CREATE TABLE platform_users (user_id bigint PRIMARY KEY, username text, first_name text);
            INSERT INTO platform_users(user_id) VALUES (301), (302);
        """)
        for schema in ("schema_v52.sql", "schema_v405_workspace_create_receipts.sql"):
            await pool.execute((ROOT / schema).read_text())
        app = web.Application()
        mini_app_workspace.setup_routes(app, pool)
        async with TestClient(TestServer(app), connector=TCPConnector(limit=24)) as client:
            async def create(payload, uid=OWNER, status=200, drop_reply=False):
                async with client.post("/api/miniapp/workspace", headers=auth(uid), json=payload) as res:
                    assert res.status == status, (status, res.status, await res.text())
                    return None if drop_reply else await res.json()

            base = {"name":"Workspace retry fixture", "description":"test",
                    "request_id":str(uuid.uuid4())}
            # Client does not consume the successful response; another client
            # retries concurrently with the identical bytes and key.
            await create(base, drop_reply=True)
            results = await asyncio.gather(*[create(base) for _ in range(24)])
            ids = {r["ws_id"] for r in results}
            assert len(ids) == 1
            ws = ids.pop()
            assert await pool.fetchval("SELECT count(*) FROM workspaces WHERE owner_id=$1", OWNER) == 1
            assert await pool.fetchval("SELECT count(*) FROM workspace_members WHERE workspace_id=$1", ws) == 1
            found = await create({**base,"name":"changed"}, status=409)
            assert "Проверьте список" in found["error"]
            assert (await create(base, uid=OTHER))["ws_id"] != ws
            await create({**base,"request_id":"invalid"}, status=400)
            async with client.get(f"/api/miniapp/workspace/{ws}", headers=auth(OTHER)) as res:
                assert res.status == 404

            # A separate key for a genuinely new workspace: race on first use.
            proposed = {**base,"request_id":str(uuid.uuid4())}
            first_wave = await asyncio.gather(*[create(proposed) for _ in range(24)])
            assert len({r["ws_id"] for r in first_wave}) == 1
            assert first_wave[0]["ws_id"] != ws

            # A database error between the two inserts must not burn the key.
            await pool.execute("ALTER TABLE workspace_members ADD CONSTRAINT fixture_error CHECK (user_id<>301) NOT VALID")
            failed = {**base,"request_id":str(uuid.uuid4()),"name":"recover after rollback"}
            await create(failed, status=500)
            assert not await pool.fetchval(
                "SELECT 1 FROM workspace_create_receipts WHERE owner_id=$1 AND request_id=$2",
                OWNER, uuid.UUID(failed["request_id"]))
            await pool.execute("ALTER TABLE workspace_members DROP CONSTRAINT fixture_error")
            assert (await create(failed))["ws_id"] > 0

            # A delayed retry cannot recreate a previously deleted workspace.
            await pool.execute("DELETE FROM workspaces WHERE id=$1", ws)
            await create(base, status=409)
            # Older clients may still create without a key.
            assert (await create({"name":"legacy fixture"}))["ws_id"] > 0
            assert await pool.fetchval("""
                SELECT count(*) FROM workspaces w WHERE NOT EXISTS (
                    SELECT 1 FROM workspace_members m WHERE m.workspace_id=w.id
                      AND m.user_id=w.owner_id AND m.role='owner')
            """) == 0
            assert await pool.fetchval("SELECT count(*) FROM workspaces WHERE owner_id=$1", OWNER) == 3
            print("OK: dropped reply, concurrent replay and cold race, scoped keys, conflict, rollback, deletion, legacy")
    finally:
        await pool.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    opts = parser.parse_args()
    with postgres(opts.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
