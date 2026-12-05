"""Signed private Geo series approval, executor handoff, and fail-closed continuation."""
from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
BASE = "/api/miniapp/global_presence"


@pytest.mark.parametrize("ending", ["done", "hold", "stop", "stale_next", "atomic", "plan_revoked"])
def test_one_approval_never_starts_an_unverified_next_wave(monkeypatch, ending):
    from database import db
    from services import geo_channel_series as series, mini_app_presence, operation_bus
    from services.geo_destination import GeoDestinationBusy

    secret = "123456:private-series-fixture"
    for key in ("MANAGER_BOT_TOKEN","BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())
    monkeypatch.setattr("bot.utils.subscription.require_plan", AsyncMock(return_value=True))
    owner = 37942810 + ["done", "hold", "stop", "stale_next", "atomic", "plan_revoked"].index(ending)
    family = ending + "a"*40

    async def scenario():
        async with asyncpg.create_pool(DSN,min_size=2,max_size=12) as pool:
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                owner, f"fixture:series:{ending}",
            )
            ids = []
            for i in range(1,4):
                plan = await db.create_global_presence_plan(
                    pool, owner, "channel", "Test", None,
                    {"rollout_key": family,"rollout_wave": i,"count":2}, {"account_ids":[account]}, status="pending",
                )
                await db.create_global_presence_targets(pool, plan, [
                    {"planned_name":f"City {i}-{j}","selected_account_id":account} for j in (1,2)
                ])
                ids.append(plan)
            app = web.Application()
            mini_app_presence.setup_routes(app,pool)
            route=f"{BASE}/{ids[0]}/series"
            async with TestClient(TestServer(app)) as client:
                async def request(method,path=route, *, who=owner, **body):
                    args={"headers":{"Authorization":"Bearer "+make_token(who,secret)}}
                    if body:
                        args["json"]=body
                    async with client.request(method,path,**args) as r:
                        return r.status, await r.json()

                async def queued():
                    return await pool.fetch(
                        "SELECT id,params->>'plan_id' AS plan,params->>'geo_series_private' AS private "
                        "FROM operation_queue WHERE owner_id=$1 ORDER BY id",owner,
                    )

                code, preview = await request("GET")
                assert code==200 and preview["review"]["channels"]==6
                assert (await request("GET",who=owner+100))[0]==404
                rev=preview["review"]["revision"]
                await pool.execute("UPDATE global_presence_targets SET planned_about='changed' WHERE plan_id=$1",ids[2])
                assert (await request("POST",action="start",revision=rev))[0]==409
                assert not await queued()
                rev=(await request("GET"))[1]["review"]["revision"]
                replays=await asyncio.gather(*(request("POST",action="start",revision=rev) for _ in range(12)))
                assert all(status==200 and body["series"]["queued_waves"]==0 for status, body in replays)
                assert not await queued()
                assert (await request("POST",f"{BASE}/{ids[1]}/launch",confirmed_destination=""))[0]==409
                if ending=="atomic":
                    async def crash(*args):
                        raise RuntimeError("fixture queue commit interrupted")
                    with monkeypatch.context() as patch:
                        patch.setattr(series,"record_claim",crash)
                        await series.advance_due(pool)
                    assert not await queued()

                async def due():
                    await pool.execute(
                        "UPDATE geo_channel_series SET due_at=now()-interval '1 second' WHERE owner_id=$1", owner)
                    await asyncio.gather(*(series.advance_due(pool) for _ in range(8)))

                async def finish(op_id, plan_id, *, evidence=True, aged=True):
                    await pool.execute(
                        """UPDATE global_presence_targets SET status='done',
                          result_asset_id=CASE WHEN $2 THEN 100000+id ELSE NULL END WHERE plan_id=$1""",
                        plan_id,evidence,
                    )
                    await pool.execute(
                        "UPDATE operation_queue SET status='done',finished_at=now()-make_interval(secs=>$2) WHERE id=$1",
                        op_id,61.0 if aged else 0.0,
                    )

                await due()
                first,=await queued()
                assert first["plan"]==str(ids[0]) and first["private"]=="true"
                await finish(first["id"],ids[0],evidence=ending!="hold",aged=ending!="done")
                if ending=="hold":
                    await due()
                    state=(await request("GET"))[1]["series"]
                    assert state["status"]=="held" and state["queued_waves"]==1
                    assert len(await queued())==1
                    return
                if ending=="stop":
                    step,wave=await series._prepare(pool,owner,family)
                    assert (await request("POST",action="stop"))[1]["series"]["status"]=="stopped"
                    with pytest.raises(GeoDestinationBusy):
                        await operation_bus.submit(pool,owner,"global_presence_channel",
                            {"plan_id":wave["id"],"confirmed_destination":""},
                            replay_presence_creation=True,geo_series_step=step)
                    await due()
                    assert len(await queued())==1
                    return
                if ending=="plan_revoked":
                    monkeypatch.setattr("bot.utils.subscription.require_plan", AsyncMock(return_value=False))
                    await due()
                    assert len(await queued())==1
                    assert (await request("GET"))[1]["series"]["status"]=="held"
                    return
                if ending=="stale_next":
                    await pool.execute("UPDATE global_presence_targets SET planned_about='changed again' WHERE plan_id=$1",ids[1])
                    await due()
                    assert len(await queued())==1
                    assert (await request("GET"))[1]["series"]["status"]=="held"
                    return
                if ending=="done":
                    await due()
                    assert len(await queued())==1, "minimum gap was bypassed"
                    await finish(first["id"],ids[0])
                await due()
                first,second=await queued()
                assert second["plan"]==str(ids[1])
                await finish(second["id"],ids[1])
                await due()
                third=(await queued())[-1]
                assert third["plan"]==str(ids[2])
                await finish(third["id"],ids[2])
                await due()
                state=(await request("GET"))[1]["series"]
                assert state["status"]=="done" and state["queued_waves"]==3
                assert [r["plan"] for r in await queued()]==list(map(str,ids))
    asyncio.run(scenario())


def test_large_private_manifest_review_has_exact_owner_scope(monkeypatch):
    from services import geo_channel_rollout, geo_channel_series, operation_bus
    from time import perf_counter

    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())
    monkeypatch.setattr("bot.utils.subscription.require_plan", AsyncMock(return_value=True))

    async def scenario():
        owner = 37942901
        async with asyncpg.create_pool(DSN,min_size=2,max_size=6) as pool:
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'fixture:private-scale','fixture') RETURNING id",
                owner,
            )
            waves = await geo_channel_rollout.save_rollout(
                pool, owner, "Private project", None, {}, {"account_ids":[account]}, [
                    {"planned_name":f"Test private asset {i}", "selected_account_id":account}
                    for i in range(20000)
                ], None,
            )
            anchor = int(waves[0]["id"])
            t0=perf_counter()
            result=await geo_channel_series.review(pool,owner,anchor)
            print(f"20,000 private targets in one reviewed series: {(perf_counter()-t0)*1000:.1f} ms")
            assert result["review"]["channels"]==20000 and result["review"]["waves"]==400
            with pytest.raises(LookupError):
                await geo_channel_series.review(pool,owner+1,anchor)
            assert (await geo_channel_series.start(pool,owner,anchor,result["review"]["revision"]))["series"]["queued_waves"]==0
            await geo_channel_series.advance_due(pool)
            assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1",owner)==1
            assert await pool.fetchval("SELECT SUM(total_items) FROM operation_queue WHERE owner_id=$1",owner)==50
            await geo_channel_series.stop(pool,owner,anchor)
    asyncio.run(scenario())
