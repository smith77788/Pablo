"""Signed catalogue references do not change Telegram, ownership or the Farm."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_farm
from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
DDL = (Path(__file__).resolve().parents[1] / "schema_v432_farm_catalogue_bookmarks.sql").read_text()


@pytest.mark.asyncio
@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
async def test_signed_owner_pins_exact_farm_references(monkeypatch):
    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    key = "synthetic-farm-catalogue-auth-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    owner, other = 40037, 40038
    auth = {"Authorization": "Bearer " + make_token(owner, key)}
    foreign = {"Authorization": "Bearer " + make_token(other, key)}
    exact, second, outside = "9007199254740993", "9007199254740995", "9007199254740996"
    name = "farm_catalogue_bookmarks_fixture"
    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute(f"""CREATE SCHEMA {name};
            CREATE TABLE {name}.farm_resources (
              id BIGINT PRIMARY KEY, owner_id BIGINT, kind TEXT, status TEXT, tg_id BIGINT,
              creator_acc_id BIGINT, creator_left BOOLEAN, title TEXT, username TEXT,
              order_id BIGINT, transferred_at TIMESTAMPTZ
            );
            CREATE TABLE {name}.tg_accounts (id BIGINT PRIMARY KEY, owner_id BIGINT, is_active BOOLEAN, session_str TEXT);
            CREATE TABLE {name}.managed_channels (owner_id BIGINT, channel_id BIGINT);
        """)
        async with asyncpg.create_pool(DSN, server_settings={"search_path": name}) as pool:
            await pool.executemany("INSERT INTO tg_accounts VALUES($1,$2,true,'synthetic-only')", [(1,owner),(2,other)])
            await pool.executemany(
                "INSERT INTO farm_resources VALUES($1,$2,$3,'ready',$4,$5,false,$6,'safe_fixture',NULL,NULL)",
                [(int(exact),owner,"channel",101,1,"Exact"),
                 (int(second),owner,"group",102,1,"Second"),
                 (int(outside),other,"channel",103,2,"Foreign")])
            app = web.Application()
            mini_app_farm.setup_routes(app, pool)
            route = "/api/miniapp/farm/catalogue"
            async with TestClient(TestServer(app)) as client:
                assert (await client.get(route)).status == 401
                assert (await client.get(route,headers=auth)).status == 503
                assert (await client.put(route,headers=auth,json={"ids":[exact],"pinned":True})).status == 503
                await pool.execute(DDL)
                await pool.execute(DDL)
                async def set_ids(ids, headers=auth, pinned=True):
                    return await client.put(route, headers=headers, json={"ids":ids,"pinned":pinned})

                assert (await set_ids([exact, outside])).status == 409
                assert (await set_ids([exact], headers=foreign)).status == 409
                assert (await set_ids([int(exact)])).status == 400
                assert (await set_ids([exact], pinned="true")).status == 400
                assert (await set_ids([exact, exact])).status == 400
                assert (await (await client.get(route, headers=auth)).json())["items"] == []

                response = await set_ids([exact, second])
                assert response.status == 200 and (await response.json())["changed"] == 2
                assert (await (await set_ids([exact,second])).json())["changed"] == 0
                response = await client.get(route+"?kind=channel&q=Exact", headers=auth)
                assert response.headers["Cache-Control"] == "no-store"
                result = await response.json()
                assert result["items"] == [{"id":exact,"title":"Exact","username":"safe_fixture",
                                             "kind":"channel","status":"ready"}]
                assert (await (await client.get(route, headers=foreign)).json())["items"] == []
                assert await pool.fetchval("SELECT count(*) FROM managed_channels") == 0
                await pool.execute("UPDATE tg_accounts SET is_active=false WHERE id=1")
                assert (await (await client.get(route, headers=auth)).json())["items"] == []
                assert (await set_ids([exact])).status == 409
                await pool.execute("UPDATE tg_accounts SET is_active=true WHERE id=1")

                await pool.execute("UPDATE farm_resources SET status='reserved',order_id=77 WHERE id=$1", int(exact))
                filtered = await (await client.get(route, headers=auth)).json()
                assert [x["id"] for x in filtered["items"]] == [second]
                assert (await set_ids([exact])).status == 409
                await pool.execute("UPDATE farm_resources SET status='transferred',transferred_at=now() WHERE id=$1", int(exact))
                assert [x["id"] for x in (await (await client.get(route, headers=auth)).json())["items"]] == [second]

                await pool.execute("INSERT INTO managed_channels VALUES($1,102)", owner)
                assert (await (await client.get(route, headers=auth)).json())["items"] == []
                assert (await (await set_ids([second], pinned=False)).json())["changed"] == 1
                assert (await (await set_ids([second], pinned=False)).json())["changed"] == 0
                assert await pool.fetchval("SELECT count(*) FROM managed_channels") == 1
                assert await pool.fetchval("SELECT count(*) FROM farm_resources") == 3
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")
        await conn.close()
