"""Check saved-view auth, validation and quota through HTTP on disposable PostgreSQL."""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from check_crm_read_path import ROOT, postgres

BASE = "/api/miniapp/views"
OWNER, OTHER = 301, 302


async def run(dsn):
    token = "1:synthetic-local-saved-views"
    os.environ.update({
        "PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": dsn,
        "BOT_TOKEN": token, "MANAGER_BOT_TOKEN": token,
        "TG_API_ID": "1", "TG_API_HASH": "fixture",
    })
    from services import mini_app_saved_views
    from services.mini_app_auth import make_token

    async with asyncpg.create_pool(
        dsn, min_size=5, max_size=5,
        server_settings={"application_name": "saved-views-fixture"},
    ) as pool:
        await pool.execute("CREATE TABLE tg_accounts (id bigint PRIMARY KEY)")
        await pool.execute((ROOT / "schema_v314_fleet_tags_views.sql").read_text())
        app = web.Application()
        mini_app_saved_views.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            async def call(method, path=BASE, uid=OWNER, **kwargs):
                headers = {"Authorization": "Bearer " + make_token(uid, token)} if uid else {}
                async with client.request(method, path, headers=headers, **kwargs) as res:
                    return res.status, await res.json()

            async def save(name, params, uid=OWNER, kind="accounts"):
                return await call("POST", uid=uid,
                                  json={"kind": kind, "name": name, "params": params})

            async def listing(uid=OWNER, kind="accounts"):
                return await call("GET", BASE + "?kind=" + kind, uid)

            assert (await listing())[1] == {"views": []}
            assert (await listing(uid=None))[0] == 401
            assert (await save("same", {}, uid=None))[0] == 401
            assert (await call("DELETE", BASE + "/1", uid=None))[0] == 401
            status, own = await save("same", {"q": "owner", "ratio": 1.25, "visible": True})
            assert status == 200
            assert (await listing(OTHER))[1] == {"views": []}
            status, other = await call("POST", uid=OTHER, json={
                "kind": "accounts", "name": "same", "params": {"q": "other"},
                "id": own["id"], "owner_id": OWNER,
            })
            assert status == 200 and other["id"] != own["id"]
            assert (await call("DELETE", BASE + f"/{own['id']}", uid=OTHER))[0] == 404
            assert (await listing())[1]["views"][0]["params"]["q"] == "owner"
            assert (await listing(OTHER))[1]["views"][0]["params"]["q"] == "other"
            assert (await call("DELETE", BASE + f"/{other['id']}", uid=OTHER))[0] == 200

            for raw in ("[]", "null", '"text"',
                        '{"kind":"accounts","name":"bad","params":{"x":NaN}}',
                        '{"kind":"accounts","name":"bad","params":{"x":Infinity}}',
                        '{"kind":"accounts","name":"bad","params":{"x":1e400}}'):
                result = await call("POST", data=raw)
                assert result[0] == 400
            for name, params in [(123, {}), ("bad", []), ("bad", {"x": 2**53}),
                                 ("bad", {"x": {"nested": 1}}), ("bad", {"x": "\0"}),
                                 ("bad", {"x": "\ud800"}), ("bad\0", {}),
                                 ("bad", {str(i): "😀" * 100 for i in range(6)})]:
                assert (await save(name, params))[0] == 400
            for view_id in (0, -1, 2**63):
                assert (await call("DELETE", BASE + f"/{view_id}"))[0] == 400

            for i in range(28):
                assert (await save(f"view-{i}", {}))[0] == 200
            assert len((await listing())[1]["views"]) == 29
            # SHARE allows both count reads in the old code, but blocks INSERT.
            # Release only after both requests are blocked in PostgreSQL.
            async with pool.acquire() as blocker:
                async with blocker.transaction():
                    await blocker.execute("LOCK TABLE saved_views IN SHARE MODE")
                    attempts = asyncio.gather(save("race-1", {}), save("race-2", {}))
                    async with asyncio.timeout(10):
                        while await pool.fetchval("""
                            SELECT count(*) FROM pg_stat_activity
                            WHERE application_name='saved-views-fixture' AND wait_event_type='Lock'
                        """) < 2:
                            await asyncio.sleep(0.01)
            assert sorted(res[0] for res in await attempts) == [200, 400]
            assert (await save("31st", {}))[0] == 400
            assert (await save("same", {"q": "updated"}))[1]["id"] == own["id"]
            views = (await listing())[1]["views"]
            assert len(views) == 30
            assert next(v for v in views if v["id"] == own["id"])["params"] == {"q": "updated"}
            assert (await save("free quota", {"q": "я" * 5000}, uid=OTHER))[1]["params"]["q"] == "я" * 100
            assert (await save("free quota", {"q": "я" * 5000}, kind="registry"))[1]["params"]["q"] == "я" * 120

            # Historically raced rows can already exceed the cap. Keep them
            # readable and editable; require deleting before adding new names.
            legacy = await pool.fetchval("""
                INSERT INTO saved_views(owner_id, kind, name)
                VALUES($1, 'accounts', 'legacy overflow') RETURNING id
            """, OWNER)
            assert (await save("new despite legacy overflow", {}))[0] == 400
            assert (await save("same", {"q": "updated again"}))[1]["id"] == own["id"]
            assert (await call("DELETE", BASE + f"/{legacy}"))[0] == 200

            await pool.execute("ALTER TABLE saved_views RENAME TO fixture_storage_unavailable")
            try:
                for kind in mini_app_saved_views.KINDS:
                    status, error = await listing(kind=kind)
                    assert status == 503 and "views" not in error
            finally:
                await pool.execute("ALTER TABLE fixture_storage_unavailable RENAME TO saved_views")
            assert len((await listing())[1]["views"]) == 30
            print("OK: access isolation, input validation, 30-view race, same-name update, read outage")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    opts = parser.parse_args()
    with postgres(opts.pg_bin.resolve(strict=True)) as dsn:
        asyncio.run(run(dsn))
