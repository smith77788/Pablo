"""Signed private catalog search with an actual database, no file transports."""
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_cloud
from services.mini_app_auth import make_token
from tests.test_restriction_cleanup_postgres import OWNER, _run, pytestmark

__all__ = ["pytestmark"]


def test_catalog_name_search_is_global_literal_paginated_and_owner_scoped(monkeypatch):
    token = "123456:synthetic-cloud-catalog"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    path = "/api/miniapp/cloud/files"

    async def scenario(pool, _):
        async def insert(owner, name):
            return await pool.fetchval(
                """INSERT INTO tg_cloud_files(owner_id,name,size_bytes,sha256,status)
                   VALUES($1,$2,42,'fixture','stored') RETURNING id""", owner, name)
        oldest = await insert(OWNER, "Сводка%_annual.pdf")
        foreign = await insert(OWNER + 1, "Сводка%_annual.pdf")
        await pool.execute(
            """INSERT INTO tg_cloud_files(owner_id,name,size_bytes,sha256,status)
               SELECT $1,'Сводка обычная ' || g, 42, 'fixture', 'stored'
               FROM generate_series(1,240) g""", OWNER)
        newer = await insert(OWNER, "другая сводка%_ANNUAL.pdf")
        app = web.Application()
        mini_app_cloud.setup_routes(app, pool)
        headers = lambda who: {"Authorization": "Bearer " + make_token(who, token)}
        try:
            async with TestClient(TestServer(app)) as client:
                body = {"name": "  СвОдКа%_annual  "}
                query = "?limit=1&offset="
                listing = await (await client.get(path + query + "0", headers=headers(OWNER))).json()
                assert listing["total"] == 242 and listing["files"][0]["id"] == newer
                first = await (await client.post(path + query + "0", headers=headers(OWNER), json=body)).json()
                second = await (await client.post(path + query + "1", headers=headers(OWNER), json=body)).json()
                assert first["total"] == second["total"] == 2
                assert first["files"][0]["id"] == newer and first["page"]["has_more"]
                assert second["files"][0]["id"] == oldest and not second["page"]["has_more"]
                other = await (await client.post(path, headers=headers(OWNER + 1), json=body)).json()
                assert other["total"] == 1 and other["files"][0]["id"] == foreign
                assert (await client.post(path, json=body)).status == 401
                for invalid in ["x" * 201, "\0", []]:
                    assert (await client.post(path, headers=headers(OWNER), json={"name": invalid})).status == 400
                assert (await client.post(path, headers=headers(OWNER), data="{")).status == 400
                assert (await client.post(path, headers=headers(OWNER), json=[])).status == 400
                assert await pool.fetchval(
                    "SELECT count(*) FROM tg_cloud_files WHERE owner_id=$1", OWNER) == 242
        finally:
            await pool.execute("DELETE FROM tg_cloud_files WHERE owner_id=ANY($1::bigint[])", [OWNER, OWNER + 1])

    asyncio.run(_run(scenario))
