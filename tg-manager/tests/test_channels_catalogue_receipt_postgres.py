"""A failed read must not become a cached empty catalogue or empty export."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api as M, mini_app_channels as C
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER, OTHER, EMPTY = 920051, 920052, 920053
SECRET = "100001:synthetic-catalogue-receipt"
PATH = "/api/miniapp/channels"
PRIVATE = "synthetic confidential database diagnostic"


def signed(uid):
    return {"Authorization": "Bearer " + make_token(uid, SECRET, sid="catalogue-fixture")}


class FailingReads:
    def __init__(self, pg):
        self.pg = pg
        self.fail = ""

    def check(self, query, kind):
        if self.fail == kind and "WITH visible AS" in query:
            raise asyncpg.PostgresConnectionError(PRIVATE)

    async def fetch(self, query, *args):
        self.check(query, "rows")
        return await self.pg.fetch(query, *args)

    async def fetchrow(self, query, *args):
        self.check(query, "counts")
        if self.fail == "blocks" and "FROM tg_block_waves" in query:
            raise asyncpg.PostgresConnectionError(PRIVATE)
        if self.fail == "missing_counts" and "WITH visible AS" in query:
            return None
        return await self.pg.fetchrow(query, *args)

    async def fetchval(self, query, *args):
        self.check(query, "total")
        if self.fail == "missing_total" and "WITH visible AS" in query:
            return None
        return await self.pg.fetchval(query, *args)


@pytest.mark.asyncio
async def test_signed_catalogue_failure_is_not_a_cached_empty(migrated_local_dsn, monkeypatch, caplog):
    monkeypatch.setattr(M, "_bot_token", lambda: SECRET)
    M._cache.clear()
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=6) as pg:
        await pg.executemany(
            "INSERT INTO managed_channels(owner_id,channel_id,title,type,is_creator,is_admin,acc_id) VALUES($1,$2,$3,$4,$5,$6,7)",
            [(OWNER, 101, "Catalogue A", "channel", True, True),
             (OWNER, 102, "Catalogue B", "supergroup", False, True),
             (OWNER, 103, "Catalogue C", "channel", False, False),
             (OTHER, 104, "foreign", "channel", True, True)],
        )
        pool = FailingReads(pg)
        app = web.Application()
        C.setup_routes(app, pool)
        try:
            async with TestClient(TestServer(app)) as client:
                assert (await client.get(PATH)).status == 401
                for i, failure in enumerate(("rows", "total", "counts", "missing_total", "missing_counts")):
                    params = {"search": "Catalogue", "limit": 1, "offset": i % 2, "fixture": i}
                    pool.fail = failure
                    r = await client.get(PATH, params=params, headers=signed(OWNER))
                    assert r.status == 503, failure
                    body = await r.json()
                    assert not {"channels", "total", "counts"}.intersection(body)
                    assert PRIVATE not in str(body)
                    pool.fail = ""
                    r = await client.get(PATH, params=params, headers=signed(OWNER))
                    assert r.status == 200
                    body = await r.json()
                    assert body["total"] == 3 and len(body["channels"]) == 1
                    assert body["channels"][0]["channel_id"] in (101, 102, 103)
                    assert body["counts"] == {"all":3,"channel":2,"group":1,"mine":1,"foreign":1}
                pool.fail = "blocks"
                r = await client.get(PATH, params={"fixture": "blocks"}, headers=signed(OWNER))
                assert r.status == 200
                body = await r.json()
                assert body["total"] == 3 and body["blocks"] is None
                assert r.headers[M.DEGRADED_HEADER] == "1"
                pool.fail = ""
                # A replay of this partial response must not lose the warning.
                r = await client.get(PATH, params={"fixture": "blocks"}, headers=signed(OWNER))
                assert r.headers[M.DEGRADED_HEADER] == "1"
                assert (await r.json())["blocks"] is None
                assert PRIVATE not in caplog.text
                r = await client.get(PATH, headers=signed(EMPTY))
                assert r.status == 200
                body = await r.json()
                assert body["channels"] == [] and body["total"] == 0
                assert all(v == 0 for v in body["counts"].values())
                body = await (await client.get(PATH, headers=signed(OTHER))).json()
                assert [r["channel_id"] for r in body["channels"]] == [104]
        finally:
            M._cache.clear()


@pytest.mark.asyncio
async def test_failed_export_is_not_csv_or_empty_links(migrated_local_dsn, monkeypatch, caplog):
    monkeypatch.setattr(M, "_bot_token", lambda: SECRET)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pg:
        await pg.executemany(
            "INSERT INTO managed_channels(owner_id,channel_id,title,type,is_creator,is_admin,acc_id) VALUES($1,$2,$3,'channel',$4,$5,7)",
            [(OWNER, 101, "OWN_TEST", True, True),
             (OWNER, 102, "MEMBER_TEST", False, False),
             (OTHER, 103, "FOREIGN_TEST", True, True)],
        )
        pool = FailingReads(pg)
        app = web.Application()
        C.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            for fmt in ("csv", "json"):
                pool.fail = "rows"
                r = await client.get(PATH + "/export", params={"format": fmt}, headers=signed(OWNER))
                assert r.status == 503 and r.content_type == "application/json"
                assert "Content-Disposition" not in r.headers
                assert "items" not in await r.json()
                pool.fail = ""
                r = await client.get(PATH + "/export", params={"format": fmt}, headers=signed(OWNER))
                assert r.status == 200
                body = await r.text()
                assert "OWN_TEST" in body and "MEMBER_TEST" not in body and "FOREIGN_TEST" not in body
            r = await client.get(PATH + "/export", params={"format": "json"}, headers=signed(EMPTY))
            assert r.status == 200 and await r.json() == {"items": [], "total": 0, "truncated": False}
        assert PRIVATE not in caplog.text
