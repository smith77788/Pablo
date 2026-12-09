"""Предпросмотр формы редактора: подписанные HTTP-запросы и реальная история."""
from __future__ import annotations

import asyncio
import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import channel_brain_store as store
from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
BASELINE = os.getenv("ED_PREVIEW_BASELINE") == "1"
OWNER, OTHER = 84727301, 84727302
OWN, SECOND, FOREIGN = -10084727301, -10084727302, -10084727303
POLICY, REVIEW = "/api/miniapp/editorial/policy", "/api/miniapp/editorial/review"


@pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")
def test_editorial_preview_is_read_only_and_scoped(monkeypatch):
    from services import mini_app_api

    secret = "123456:synthetic-editorial-preview"
    monkeypatch.setenv("BOT_TOKEN", secret)
    auth = {"Authorization": "Bearer " + make_token(OWNER, secret)}
    repeated = "Курс по налогам стартует в понедельник, запишитесь сегодня"
    text = "Черновик содержит запрет и новые слова"
    form = {"forbidden_words": ["запрет"], "dup_threshold": 0.835}

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=4) as pool:
            await pool.executemany(
                "INSERT INTO managed_channels(owner_id,acc_id,channel_id,title) "
                "VALUES($1,0,$2,'Фикстура')",
                [(OWNER, OWN), (OWNER, SECOND), (OTHER, FOREIGN)],
            )
            await store.save_profile(pool, OWNER, "*",
                                     brand_rules={"forbidden_words": ["общее"]}, dup_threshold=0.835)
            await pool.executemany(
                "INSERT INTO va_channel_posts(owner_id,channel_key,body) VALUES($1,$2,$3)",
                [(OWNER, str(SECOND), repeated), (OTHER, str(OWN), repeated)],
            )
            app = web.Application()

            class FixturePool:
                fail = False

                def __getattr__(self, name):
                    return getattr(pool, name)

                async def fetch(self, sql, *params):
                    if self.fail and "FROM va_channel_posts" in sql:
                        raise asyncpg.ConnectionDoesNotExistError("synthetic checkout lost")
                    return await pool.fetch(sql, *params)

            fixture = FixturePool()
            mini_app_api.setup_routes(app, fixture)
            async with TestClient(TestServer(app)) as client:
                async def review(channel, draft=text, rules=form):
                    async with client.post(f"{REVIEW}?channel={channel}", headers=auth,
                                           json={"text": draft, "policy": rules}) as response:
                        return response.status, await response.json()

                async with client.get(f"{POLICY}?channel={OWN}", headers=auth) as response:
                    assert response.status == 200
                    policy = (await response.json())["policy"]
                    assert not policy["configured"]
                    assert policy["forbidden_words"] == ([] if BASELINE else ["общее"])
                    if not BASELINE:
                        assert policy["dup_threshold"] == pytest.approx(0.835)

                changed = await review(OWN)
                assert changed[0] == 200 and changed[1]["needs_review"] is not BASELINE
                if not BASELINE:
                    assert "«запрет»" in " ".join(changed[1]["reasons"])

                clean = await review(OWN, repeated)
                assert clean[0] == 200 and clean[1]["similarity"] == (100 if BASELINE else 0)
                second = await review(SECOND, repeated)
                assert second[0] == 200 and second[1]["similarity"] == 100
                forbidden = await review(FOREIGN)
                assert forbidden[0] == (200 if BASELINE else 404)
                assert (await review(OWN, rules={"max_chars": -2}))[0] == (200 if BASELINE else 400)
                fixture.fail = True
                unavailable = await review(OWN)
                assert unavailable[0] == (200 if BASELINE else 503)
                if not BASELINE:
                    assert "needs_review" not in unavailable[1]
                    assert (await review(10**25))[0] == 404
                assert await pool.fetchval(
                    "SELECT array_agg(channel_key) FROM va_channel_brain WHERE owner_id=$1", OWNER,
                ) == ["*"]
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                print(f"policy_hit={changed[1]['needs_review']} unrelated_similarity={clean[1]['similarity']} "
                      f"foreign_http={forbidden[0]} failed_history_http={unavailable[0]}")

    asyncio.run(scenario())
