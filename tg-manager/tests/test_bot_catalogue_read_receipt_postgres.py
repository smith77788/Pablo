"""A failed owner bot catalogue read must not be cached as a genuine empty list."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import mini_app_api as api, mini_app_bots as routes
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 951002
OTHER = 951003
PRIVATE = "SYNTHETIC_SECRET_CATALOGUE_EXCEPTION"


class FaultPool:
    def __init__(self, pool, fault):
        self.pool, self.fault = pool, fault
        self.reads = 0

    async def fetch(self, query, *args):
        if "SELECT DISTINCT mb.bot_id" in query:
            self.reads += 1
            assert args[0] in (OWNER, OTHER, OTHER+1)
            if "mb.last_error" in query:
                if self.fault in ("legacy", "fallback"):
                    raise asyncpg.UndefinedColumnError(PRIVATE)
                if self.fault == "primary":
                    raise RuntimeError(PRIVATE)
                if self.fault == "empty":
                    return []
            elif self.fault == "fallback":
                raise RuntimeError(PRIVATE)
        return await self.pool.fetch(query, *args)

    async def fetchval(self, query, *args):
        if "COUNT(DISTINCT mb.bot_id)" in query:
            self.reads += 1
            assert args[0] in (OWNER, OTHER, OTHER+1)
            if self.fault == "count":
                raise RuntimeError(PRIVATE)
            if self.fault == "badcount":
                return False
            if self.fault == "contradiction":
                return 0
        return await self.pool.fetchval(query, *args)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["primary", "fallback", "count", "badcount", "empty", "contradiction", "legacy"])
async def test_owner_catalogue_failed_receipt_not_cached(migrated_local_dsn, monkeypatch, fault, caplog):
    secret = "100000:synthetic-catalogue"
    monkeypatch.setattr(api, "_bot_token", lambda: secret)
    api._cache.clear()
    try:
        async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pg:
            await pg.execute(
                "INSERT INTO managed_bots(bot_id,token,added_by,username) VALUES"
                "($1,'fixture-token-a',$2,'fixture_a'),($3,'fixture-token-b',$4,'fixture_b')",
                951020, OWNER, 951021, OTHER)
            pool = FaultPool(pg, fault)
            app = web.Application()
            routes.setup_routes(app, pool)
            path = "/api/miniapp/bots?limit=10&offset=0"
            def auth(uid):
                return {"Authorization": "Bearer " + make_token(uid, secret, sid="bot-catalogue")}
            async with TestClient(TestServer(app)) as client:
                assert (await client.get(path)).status == 401
                assert pool.reads == 0
                res = await client.get(path, headers=auth(OWNER))
                body = await res.json()
                if fault == "legacy":
                    assert res.status == 200 and body["total"] == 1
                    assert [b["bot_id"] for b in body["bots"]] == [951020]
                else:
                    assert res.status == 503 and "bots" not in body and "total" not in body
                    reads = pool.reads
                    pool.fault = None
                    recovered = await client.get(path, headers=auth(OWNER))
                    data = await recovered.json()
                    assert recovered.status == 200 and pool.reads > reads
                    assert data["total"] == 1 and [b["bot_id"] for b in data["bots"]] == [951020]
                    before = pool.reads
                    assert await (await client.get(path, headers=auth(OWNER))).json() == data
                    assert pool.reads == before
                    stranger = await (await client.get(path, headers=auth(OTHER))).json()
                    assert stranger["total"] == 1 and [b["bot_id"] for b in stranger["bots"]] == [951021]
                    empty = await (await client.get(path, headers=auth(OTHER+1))).json()
                    assert empty["bots"] == [] and empty["total"] == 0
                    exhausted = await client.get("/api/miniapp/bots?limit=10&offset=2", headers=auth(OWNER))
                    assert exhausted.status == 200
                    assert (await exhausted.json())["total"] == 1
                assert PRIVATE not in str(body) + caplog.text
    finally:
        api._cache.clear()
