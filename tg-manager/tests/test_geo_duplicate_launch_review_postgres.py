"""Owner-only saved Geo launch confirmation; no worker/Telegram execution."""
import asyncio
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")


def test_owner_reviews_exact_duplicate_titles_before_first_launch(monkeypatch):
    from services import mini_app_presence, operation_bus
    from services.mini_app_auth import make_token

    owner, outsider, secret = 9123790, 9123791, "1:geo-duplicates-review"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())

    async def run():
        async with asyncpg.create_pool(DSN) as pool:
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1),($2)", owner, outsider)
            try:
                async def insert_plan(*titles):
                    plan = await pool.fetchval("""
                        INSERT INTO global_presence_plans(owner_id,asset_type,name_pattern,status)
                        VALUES($1,'channel','Owner test','pending') RETURNING id
                    """, owner)
                    await pool.executemany("""
                        INSERT INTO global_presence_targets(plan_id,planned_name,city,role)
                        VALUES($1,$2,$3,$4)
                    """, [(plan, title, city, role) for title, city, role in titles])
                    return plan

                a = await insert_plan(("Community News", "North", None), ("Community News", "South", None))
                b = await insert_plan(("Community News", "North", None), ("Library News", "South", None),
                                      ("Community News", "East", "__existing_channel"))
                app = web.Application()
                mini_app_presence.setup_routes(app, pool)
                path = "/api/miniapp/global_presence/"
                headers = {"Authorization": "Bearer " + make_token(owner, secret)}
                outsider_headers = {"Authorization": "Bearer " + make_token(outsider, secret)}
                async with TestClient(TestServer(app)) as client:
                    launch_a = path + str(a) + "/launch"
                    r = await client.post(launch_a, headers=headers, json={})
                    assert r.status == 409
                    assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", owner) == 0
                    details = await (await client.get(path + str(a) + "?limit=1&q=South", headers=headers)).json()
                    review = details["title_review"]
                    assert review["duplicate_title_extras"] == 1
                    assert review["revision"]
                    assert len(details["targets"]) == 1
                    assert (await client.post(launch_a, headers=outsider_headers,
                                              json={"confirmed_title_review": review["revision"]})).status == 404
                    # Same duplicate count, different actual title: a count-only
                    # acknowledgment must not authorize the changed preview.
                    await pool.execute("UPDATE global_presence_targets SET planned_name='Public Updates' WHERE plan_id=$1", a)
                    r = await client.post(launch_a, headers=headers, json={"confirmed_title_review": review["revision"]})
                    assert r.status == 409
                    latest = (await r.json())["title_review"]
                    assert latest["duplicate_title_extras"] == 1
                    assert latest["revision"] != review["revision"]
                    r = await client.post(launch_a, headers=headers, json={"confirmed_title_review": latest["revision"]})
                    assert r.status == 200
                    accepted = (await r.json())["operation_id"]
                    r = await client.post(launch_a, headers=headers, json={})
                    assert r.status == 200
                    assert (await r.json())["operation_id"] == accepted
                    details = await (await client.get(path + str(b), headers=headers)).json()
                    assert details["title_review"] is None
                    assert (await client.post(path + str(b) + "/launch", headers=headers, json={})).status == 200
                    assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", owner) == 2
            finally:
                # The real signed route commits queue rows via other pooled
                # connections. Leaving them pending lets later dispatcher
                # fixtures claim this test's jobs before their own.
                owners = [owner, outsider]
                async with pool.acquire() as conn, conn.transaction():
                    await conn.execute(
                        "DELETE FROM operation_queue WHERE owner_id=ANY($1::bigint[])", owners)
                    await conn.execute(
                        "DELETE FROM global_presence_plans WHERE owner_id=ANY($1::bigint[])", owners)
                    await conn.execute(
                        "DELETE FROM platform_users WHERE user_id=ANY($1::bigint[])", owners)
    asyncio.run(run())
