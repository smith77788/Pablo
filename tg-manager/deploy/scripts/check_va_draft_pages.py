"""Rehearse the signed VA draft review routes on disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

OWNER, OTHER = 301, 302
VA = "/api/miniapp/va"


async def run(dsn):
    os.environ.update({"PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
                       "BOT_TOKEN": "1:synthetic-editor-draft-pages",
                       "MANAGER_BOT_TOKEN": "1:synthetic-editor-draft-pages",
                       "TG_API_ID": "1", "TG_API_HASH": "fixture"})
    from services import channel_admin, mini_app_va, va_workspace
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        for name in (19, "223_va_channel_posts", "228_va_channel_admin", "245_va_media"):
            await pool.execute((ROOT / f"schema_v{name}.sql").read_text())
        await pool.execute("""
            INSERT INTO va_admin_drafts(owner_id, channel_id, body, created_at)
            SELECT $1, CASE WHEN g<=113 THEN 7 ELSE 8 END, 'own-'||g, '2026-04-05T12:00:00Z'
            FROM generate_series(1, 126) g;
        """, OWNER)
        foreign_cursor = await pool.fetchval("""
            INSERT INTO va_admin_drafts(owner_id, channel_id, body, created_at)
            VALUES($1,7,'foreign-draft','2026-04-05T12:00:00Z') RETURNING id
        """, OTHER)

        async def local_workspace(db, owner, cid):
            return {"drafts": await channel_admin.list_drafts(db, owner, cid)}

        app = web.Application()
        mini_app_va.setup_routes(app, pool)
        with (patch.object(channel_admin, "list_channels_page", new=AsyncMock(return_value={"channels": []})),
              patch.object(channel_admin, "network_overview", new=AsyncMock(return_value=None)),
              patch.object(va_workspace, "load_workspace", new=local_workspace)):
            async with TestClient(TestServer(app)) as client:
                async def get(suffix, owner=OWNER, status=200):
                    headers = {} if owner is None else {
                        "Authorization": "Bearer " + make_token(owner, os.environ["BOT_TOKEN"])}
                    async with client.get(VA + suffix, headers=headers) as response:
                        assert response.status == status, (response.status, await response.text())
                        return await response.json()

                first = await get("/channels?page=0")
                assert [draft["id"] for draft in first["drafts"]] == list(range(126, 76, -1))
                first_cursor = first["drafts"][-1]["cursor_id"]
                assert first_cursor == "77"
                # Stable when a displayed row is decided and newer drafts arrive.
                await pool.execute("UPDATE va_admin_drafts SET status='rejected' WHERE id=77")
                await pool.execute("""
                    INSERT INTO va_admin_drafts(owner_id,channel_id,body,created_at)
                    VALUES($1,7,'new draft','2026-04-06T12:00:00Z')
                """, OWNER)
                second = await get(f"/channels?drafts_before={first_cursor}")
                third = await get(f'/channels?drafts_before={second["next_cursor"]}')
                merged = first["drafts"] + second["drafts"] + third["drafts"]
                assert [draft["id"] for draft in merged] == list(range(126, 0, -1))
                assert third["next_cursor"] is None

                sub_first = await get("/channel/7")
                sub_cursor = sub_first["drafts"][-1]["cursor_id"]
                sub_second = await get(f"/channel/7?drafts_before={sub_cursor}")
                sub_third = await get(f'/channel/7?drafts_before={sub_second["next_cursor"]}')
                channel_drafts = sub_first["drafts"] + sub_second["drafts"] + sub_third["drafts"]
                assert len({draft["id"] for draft in channel_drafts}) == len(channel_drafts) == 113
                assert all(draft["channel_id"] == "7" for draft in channel_drafts)
                assert all(draft["id"] != 77 for draft in channel_drafts)
                assert sub_third["next_cursor"] is None

                absent = await get("/channels?drafts_before=9999")
                foreign = await get(f"/channels?drafts_before={foreign_cursor}")
                assert absent == foreign == {"ok": True, "drafts": [], "next_cursor": None}
                assert await get("/channel/7?drafts_before=126") == absent  # owned, wrong channel
                assert await get(f"/channels?drafts_before={first_cursor}", OTHER) == absent
                await get(f"/channels?drafts_before={first_cursor}", None, 401)
                for invalid in ("", "0", "-1", "001", "1.5", "9223372036854775808", "１", "%2B1"):
                    await get(f"/channels?drafts_before={invalid}", status=400)
        print("OK: 126 equal-time drafts, stable global/per-channel cursor pages, no leaks or skipped drafts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with postgres(args.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
