"""Repair an owned Geo draft in-place, without launching Telegram."""
import asyncio
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
OWNER, OTHER = 82639001, 82639002
pytestmark = pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")


def test_repair_preserves_targets_and_is_serialized_with_first_launch(monkeypatch):
    from services import mini_app_api, operation_bus

    secret = "123456:synthetic-geo-repair"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=3, max_size=12) as pool:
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
                assert (await req("GET", plan))[1]["ecosystem_destination"] == str(winner)
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                assert (await req("POST", launch, json={"confirmed_destination": str(old)}))[0] == 409
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                code, accepted = await req("POST", launch, json={"confirmed_destination": str(winner)})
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
    asyncio.run(scenario())
