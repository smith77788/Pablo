"""Manual farm creation must show and confirm one exact owner plan."""
import asyncio

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_signed_farm_job_preview_requires_same_review_and_only_creates_once(monkeypatch, migrated_local_dsn):
    from services import channel_change_approval, mini_app_api, mini_app_farm, operation_bus
    from services.mini_app_auth import make_token

    uid, secret = 983001, "only-a-disposable-farm-confirmation-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    monkeypatch.setenv("BOT_TOKEN", secret)
    starts = []

    async def enqueue(*args, **kwargs):
        starts.append((args, kwargs))
        return 761

    monkeypatch.setattr(operation_bus, "submit", enqueue)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        async def account(owner, phone, name):
            return await pool.fetchval(
                """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,username)
                   VALUES($1,$2,'synthetic_session',true,$3) RETURNING id""", owner, phone, name,
            )

        mine = await account(uid, "+79990000111", "review_candidate")
        alien = await account(uid + 1, "+79990000112", "unrelated")
        app = web.Application()
        mini_app_farm.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as http:
            async def post(path, data, *, owner=uid):
                headers = {"Authorization": "Bearer " + make_token(owner, secret)} if owner else {}
                async with http.post("/api/miniapp/farm/jobs" + path, json=data, headers=headers) as res:
                    return res.status, await res.json()

            plan = {"kind": "channel", "count": 2, "account_ids": [], "with_discussion": True}
            assert (await post("", plan))[0] == 409
            assert (await post("/preview", plan, owner=0))[0] == 401
            assert (await post("/preview", {**plan, "account_ids": [alien]}))[0] == 400
            code, seen = await post("/preview", plan)
            assert code == 200 and seen["plan"]["with_discussion"]
            assert seen["plan"]["accounts"] == [{"id": str(mine), "name": "@review_candidate", "premium": False}]
            assert not starts
            assert await pool.fetchval("SELECT count(*) FROM farm_create_jobs") == 0
            req = {"plan": plan, "confirmation": seen["confirmation"]}
            assert (await post("", req, owner=uid+1))[0] == 409
            assert (await post("", {**req, "plan": {**plan, "count": 3}}))[0] == 409
            payload = channel_change_approval._read(seen["confirmation"])
            expired = channel_change_approval._sign({**payload, "expires": 1})
            assert (await post("", {**req, "confirmation": expired}))[0] == 409
            added = await account(uid, "+79990000113", "new_since_preview")
            assert (await post("", req))[0] == 409
            assert not starts
            assert await pool.fetchval("SELECT count(*) FROM farm_create_jobs") == 0
            await pool.execute("UPDATE tg_accounts SET is_active=false WHERE id=$1", added)
            _, seen = await post("/preview", plan)
            req["confirmation"] = seen["confirmation"]
            results = await asyncio.gather(post("", req), post("", req))
            assert [c for c, _ in results] == [200, 200]
            assert len(starts) == 1
            assert sum(bool(body.get("already_confirmed")) for _, body in results) == 1
            assert len({body["job"]["id"] for _, body in results}) == 1
            row = await pool.fetchrow("SELECT requested, account_ids FROM farm_create_jobs")
            assert tuple(row) == (2, [mine])
