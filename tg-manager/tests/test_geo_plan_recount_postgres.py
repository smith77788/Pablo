"""The Geo page and root total come from one read snapshot."""
import asyncio
import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
def test_geo_page_recount_with_other_owner_and_hidden_wave(monkeypatch):
    from services import mini_app_presence
    from services.mini_app_auth import make_token

    owner, other = 9123421, 9123422
    secret = "1:geo-recount-fixture"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)

    class PagePool:
        def __init__(self, pool):
            self.pool = pool
            self.pages = 0

        async def fetch(self, sql, *args):
            self.pages += 1
            return await self.pool.fetch(sql, *args)

        async def fetchval(self, *_):
            raise ConnectionError("separate recount connection dropped")

    async def run():
        async with asyncpg.create_pool(DSN) as pool:
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1),($2)", owner, other)
            try:
                await pool.execute("""
                    INSERT INTO global_presence_plans(owner_id,asset_type,name_pattern,geo_selection)
                    VALUES($1,'channel','Draft A','{}'),
                          ($1,'channel','Wave one','{"rollout_key":"fixture-recount","rollout_wave":1}'),
                          ($1,'channel','Wave two','{"rollout_key":"fixture-recount","rollout_wave":2}'),
                          ($2,'channel','Other owner','{"rollout_key":"fixture-recount","rollout_wave":1}')
                """, owner, other)
                page_pool = PagePool(pool)
                app = web.Application()
                mini_app_presence.setup_routes(app, page_pool)
                headers = {"Authorization": "Bearer " + make_token(owner, secret)}
                async with TestClient(TestServer(app), headers=headers) as client:
                    root = "/api/miniapp/global_presence"
                    r = await client.get(root + "?limit=1")
                    assert r.status == 200
                    first = await r.json()
                    assert first["total"] == 2
                    assert len(first["plans"]) == 1
                    assert first["page"]["has_more"] is True
                    end = await (await client.get(root + "?limit=1&offset=1")).json()
                    assert end["total"] == 2
                    assert {end["plans"][0]["name_pattern"], first["plans"][0]["name_pattern"]} == {
                        "Draft A", "Wave one",
                    }
                    assert end["page"]["has_more"] is False
                    empty = await (await client.get(root + "?limit=1&offset=9")).json()
                    assert empty["plans"] == []
                    assert empty["total"] == 2
                    assert empty["page"]["has_more"] is False
                    assert page_pool.pages == 3
            finally:
                await pool.execute("DELETE FROM global_presence_plans WHERE owner_id IN ($1,$2)", owner, other)
                await pool.execute("DELETE FROM platform_users WHERE user_id IN ($1,$2)", owner, other)

    asyncio.run(run())
