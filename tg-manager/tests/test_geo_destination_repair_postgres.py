"""Repair an owned Geo draft in-place, without launching Telegram."""
import asyncio
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn as migrated_local_dsn

DSN = os.getenv("INFRAGRAM_TEST_DSN")
OWNER, OTHER = 82639001, 82639002
pytestmark = pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")


@pytest.mark.asyncio
async def test_repair_preserves_targets_and_is_serialized_with_first_launch(monkeypatch, migrated_local_dsn):
    from services import mini_app_api, operation_bus

    secret = "123456:synthetic-geo-repair"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())

    async def scenario():
        # This scenario deliberately leaves its accepted operation pending. A
        # disposable database keeps it out of other tests' global worker claims.
        async with asyncpg.create_pool(migrated_local_dsn, min_size=3, max_size=12) as pool:
            async def eco(name, owner=OWNER, state="active"):
                return await pool.fetchval(
                    "INSERT INTO ecosystems(owner_id,name,status) VALUES($1,$2,$3) RETURNING id",
                    owner, name, state,
                )

            old, new, second, foreign, archived = await asyncio.gather(
                eco("Снятая"), eco("Новая"), eco("Вторая"), eco("Чужая", OTHER), eco("Архив", state="archived"),
            )
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'fixture:geo-repair','test') RETURNING id",
                OWNER,
            )
            managed = await pool.fetchval(
                """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,is_admin)
                   VALUES($1,$2,-10082639001,'Свой','channel',TRUE) RETURNING id""", OWNER, account,
            )
            body = {"name_pattern": "Свой {{CITY_NAME}}", "asset_type": "channel", "ecosystem_id": old,
                    "account_ids": [account], "per_city": 2,
                    "custom_cities": "\n".join(f"City{i}, Ukraine, ua" for i in range(250)),
                    "existing_assignments": [{"city_index": 0, "slot": 0, "managed_id": managed}]}
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                async def req(method, path, owner=OWNER, **opts):
                    auth = {"Authorization": "Bearer "+make_token(owner, secret)}
                    async with client.request(method, path, headers=auth, **opts) as response:
                        return response.status, await response.json()

                route = "/api/miniapp/global_presence"
                code, created = await req("POST", route, json=body)
                assert code == 200, created
                pid = created["plan_id"]
                plan = f"{route}/{pid}"
                fix = plan + "/ecosystem"
                launch = plan + "/launch"
                assert (await req("PUT", fix, json={"ecosystem_id": new}))[0] == 409
                assert (await req("DELETE", f"/api/miniapp/ecosystem/{old}"))[0] == 200
                before = await pool.fetch("SELECT * FROM global_presence_targets WHERE plan_id=$1 ORDER BY id", pid)
                assert len(before) == 500
                for invalid in (foreign, archived):
                    assert (await req("PUT", fix, json={"ecosystem_id": invalid}))[0] == 404
                assert (await req("PUT", fix, owner=OTHER, json={"ecosystem_id": new}))[0] == 404
                assert (await req("PUT", fix, json={"ecosystem_id": True}))[0] == 400
                # Requests racing with different new choices may not overwrite the winner.
                results = await asyncio.gather(*(req("PUT", fix, json={"ecosystem_id": i}) for i in (new, second)))
                assert sorted(r[0] for r in results) == [200, 409]
                winner = [new,second][next(i for i,r in enumerate(results) if r[0] == 200)]
                repeats = await asyncio.gather(*(req("PUT", fix, json={"ecosystem_id": winner}) for _ in range(6)))
                assert [r[0] for r in repeats] == [200]*6
                assert await pool.fetch("SELECT * FROM global_presence_targets WHERE plan_id=$1 ORDER BY id", pid) == before
                reviewed = (await req("GET", plan))[1]
                assert reviewed["ecosystem_destination"] == str(winner)
                confirmation = {"confirmed_title_review": reviewed["title_review"]["revision"]}
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                assert (await req("POST", launch, json={**confirmation, "confirmed_destination": str(old)}))[0] == 409
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                code, accepted = await req("POST", launch, json={**confirmation, "confirmed_destination": str(winner)})
                assert code == 200
                assert (await req("PUT", fix, json={"ecosystem_id": winner}))[0] == 409
                assert (await req("POST", launch, json={"confirmed_destination": str(old)}))[1]["operation_id"] == accepted["operation_id"]
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 1
                old2 = await eco("Второй снятый")
                ordinary = {k: v for k, v in body.items() if k != "existing_assignments"}
                code, draft = await req("POST", route, json={**ordinary, "ecosystem_id": old2})
                assert code == 200
                another = f"{route}/{draft['plan_id']}"
                assert (await req("DELETE", f"/api/miniapp/ecosystem/{old2}"))[0] == 200
                assert (await req("PUT", another + "/ecosystem", json={"ecosystem_id": None}))[0] == 200
                assert (await req("PUT", another + "/ecosystem", json={"ecosystem_id": None}))[0] == 200
                assert (await req("PUT", another + "/ecosystem", json={"ecosystem_id": winner}))[0] == 409
                state = (await req("GET", another))[1]
                assert state["ecosystem_destination"] is None and not state["ecosystem_unavailable"]
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 1
                print("retained_targets=500 repair_requests_after_loss=6 launch_before_confirm=0 launch_after_confirm=1")
    await scenario()


def test_geo_destination_search_reaches_old_exact_id_and_never_returns_foreign_or_archived(monkeypatch):
    from time import perf_counter
    from statistics import median
    from services import mini_app_api

    secret = "123456:synthetic-geo-search"
    monkeypatch.setenv("BOT_TOKEN", secret)
    owner, other = OWNER+10, OTHER+10
    exact_id = 9007199254741099

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=5) as pool:
            await pool.execute(
                """INSERT INTO ecosystems (owner_id,name,status,region,updated_at)
                   SELECT $1,'План '||i::text,'active','Центр',now() - i*interval '1 minute'
                   FROM generate_series(1,1000) i""", owner)
            await pool.executemany("""
                INSERT INTO ecosystems (id,owner_id,name,status,region,updated_at)
                VALUES ($1,$2,$3,$4,$5,now()-interval '5 days')
            """, [
                (exact_id,owner,"Север 100%_","active","Полесье"),
                (exact_id+1,owner,"Север 100%_","archived","Полесье"),
                (exact_id+2,other,"Север 100%_","active","Полесье"),
                (exact_id+3,owner,"Север 100XY","active","Юг"),
            ])
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'fixture:exact-destination','test') RETURNING id",
                owner,
            )
            app=web.Application()
            mini_app_api.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                async def req(method,path,uid=owner,**kwargs):
                    auth={"Authorization":"Bearer "+make_token(uid,secret)} if uid else {}
                    async with client.request(method,path,headers=auth,**kwargs) as r:
                        return r.status,await r.json()

                path="/api/miniapp/ecosystems"
                assert (await req("GET",path+"?geo_choices=1",uid=None))[0]==401
                assert (await req("GET",path,params={"geo_choices":"1","q":"x"*101}))[0]==400
                code,normal=await req("GET",path+"?limit=300")
                assert code==200 and len(normal["ecosystems"])==300 and normal["page"]["total"]==1003
                assert not any(x["id_text"]==str(exact_id) for x in normal["ecosystems"])

                async def search(query="",limit=30,offset=0,uid=owner):
                    code,data=await req("GET",path,uid,params={
                        "geo_choices":"1","q":query,"limit":limit,"offset":offset})
                    assert code==200,data
                    return data
                exact=(await search(str(exact_id)))["ecosystems"]
                assert exact==[{"id_text":str(exact_id),"name":"Север 100%_","region":"Полесье"}]
                for text in ("полесье","север 100%_","100%_"):
                    assert (await search(text))["ecosystems"]==exact
                assert (await search(str(exact_id+1)))["ecosystems"]==[]
                assert (await search(str(exact_id),uid=other))["ecosystems"]==[]
                assert (await search("план 2",1))["page"]["has_more"]
                assert (await search("север 100%_",1))["page"]["has_more"] is False
                last=await search("",30,1001)
                assert len(last["ecosystems"])==1 and last["page"]["has_more"] is False

                query_ms,normal_ms=[],[]
                for _ in range(8):
                    start=perf_counter()
                    await req("GET",path+"?limit=300")
                    normal_ms.append((perf_counter()-start)*1e3)
                    start=perf_counter()
                    await search("Полесье")
                    query_ms.append((perf_counter()-start)*1e3)
                print(f"geo 1000 owned: 300-row legacy list {median(normal_ms):.1f}ms; "
                      f"filtered destination {median(query_ms):.1f}ms (different payloads)")

                code,plan=await req("POST","/api/miniapp/global_presence",json={
                    "name_pattern":"Fixture {{CITY_NAME}}","asset_type":"channel",
                    "account_ids":[account],"ecosystem_id":exact[0]["id_text"],
                    "custom_cities":"Rivne, Ukraine, ua"})
                assert code==200,plan
                assert await pool.fetchval(
                    "SELECT ecosystem_id FROM global_presence_plans WHERE owner_id=$1 AND id=$2",
                    owner, plan["plan_id"])==exact_id
                assert await pool.fetchval(
                    "SELECT count(*) FROM operation_queue WHERE owner_id=$1",owner)==0

    asyncio.run(scenario())
