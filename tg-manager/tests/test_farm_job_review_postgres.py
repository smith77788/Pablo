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

            plan = {"kind": "channel", "count": 2, "account_ids": [], "with_discussion": True,
                    "resource_description": "Описание владельца <без HTML>"}
            assert (await post("", plan))[0] == 409
            assert (await post("/preview", plan, owner=0))[0] == 401
            assert (await post("/preview", {**plan, "account_ids": [alien]}))[0] == 400
            code, seen = await post("/preview", plan)
            assert code == 200 and seen["plan"]["with_discussion"]
            assert seen["plan"].get("resource_description") == plan["resource_description"]
            assert "Описание: " + plan["resource_description"] in seen["review_lines"]
            assert (await post("/preview", {**plan, "resource_description": "я" * 256}))[0] == 400
            assert (await post("/preview", {**plan, "resource_short_info": "Только для ботов"}))[0] == 400
            assert seen["plan"]["accounts"] == [{"id": str(mine), "name": "@review_candidate", "premium": False}]
            profile = await pool.fetchval(
                """INSERT INTO farm_profiles(owner_id,name,topic,preset,ai_share,schedule_days)
                   VALUES($1,'fixture profile','Профильная тема','slow',0,9) RETURNING id""", uid)
            await pool.execute(
                "INSERT INTO farm_templates(owner_id,profile_id,body) VALUES($1,$2,'fixture')", uid, profile)
            with_profile = {**plan, "profile_id": profile, "title_base": "Основа владельца"}
            code, pick = await post("/preview", with_profile)
            assert code == 200
            assert pick["plan"]["title_source"] == "example"
            assert pick["plan"]["title_topic"] == "Основа владельца"
            assert pick["plan"]["title_base"] == "Основа владельца"
            assert pick["plan"]["publication"] == {"preset": "slow", "ai_share": 0,
                                                  "schedule_days": 9, "has_templates": True}
            code, bot = await post("/preview", {**with_profile, "kind": "bot", "count": 1,
                                                  "resource_short_info": "О боте"})
            assert code == 200 and bot["plan"]["publication"] is None
            assert bot["plan"].get("resource_short_info") == "О боте"
            assert "Краткая информация: О боте" in bot["review_lines"]
            assert bot["plan"]["title_source"] == "exact" and bot["plan"]["title_topic"] == "Основа владельца"
            assert bot["plan"]["with_discussion"] is False
            assert seen["plan"]["publication"]["schedule_days"] == 0
            await pool.execute("DELETE FROM farm_templates WHERE profile_id=$1", profile)
            code, no_templates = await post("/preview", with_profile)
            assert code == 200
            assert any("ИИ отключён, заготовок нет" in line for line in no_templates["review_lines"])
            assert not any("используется ИИ" in line for line in no_templates["review_lines"])
            await pool.execute(
                "INSERT INTO farm_templates(owner_id,profile_id,body) VALUES($1,$2,'fixture')", uid, profile)
            await pool.execute("UPDATE farm_profiles SET schedule_days=10 WHERE owner_id=$1 AND id=$2", uid, profile)
            assert (await post("", {"plan": with_profile, "confirmation": pick["confirmation"]}))[0] == 409
            assert not starts
            assert await pool.fetchval("SELECT count(*) FROM farm_create_jobs") == 0
            req = {"plan": plan, "confirmation": seen["confirmation"]}
            assert (await post("", req, owner=uid+1))[0] == 409
            assert (await post("", {**req, "plan": {**plan, "count": 3}}))[0] == 409
            assert (await post("", {**req, "plan": {**plan, "resource_description": "Не подтверждалось"}}))[0] == 409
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
            row = await pool.fetchrow("SELECT requested, account_ids, resource_description FROM farm_create_jobs")
            assert tuple(row) == (2, [mine], plan["resource_description"])
