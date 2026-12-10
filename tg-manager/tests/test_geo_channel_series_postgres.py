"""Signed private Geo series approval, executor handoff, and fail-closed continuation."""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
BASE = "/api/miniapp/global_presence"


@asynccontextmanager
async def _series_pool(owner, *, max_size, displaced_owner=None):
    """Own the disposable rows produced by the scheduler, including failures."""
    async with asyncpg.create_pool(DSN, min_size=2, max_size=max_size) as pool:
        try:
            yield pool
        finally:
            async with pool.acquire() as conn, conn.transaction():
                # One negative test rewrites its receipt's owner. Delete it
                # only when its plan still belongs to this fixture.
                if displaced_owner is not None:
                    await conn.execute("""
                        DELETE FROM operation_queue WHERE owner_id=$1
                        AND params->>'plan_id' IN (
                            SELECT id::text FROM global_presence_plans WHERE owner_id=$2
                        )
                    """, displaced_owner, owner)
                await conn.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)
                await conn.execute("DELETE FROM global_presence_plans WHERE owner_id=$1", owner)
                await conn.execute("DELETE FROM tg_accounts WHERE owner_id=$1", owner)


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
        async with _series_pool(owner, max_size=12) as pool:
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
        async with _series_pool(owner, max_size=6) as pool:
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
            # Seed a late-stage snapshot to exercise the entire read surface, not execution.
            await pool.execute(
                """UPDATE global_presence_targets t SET status='done',result_asset_id=9007199254740992+t.id
                    FROM global_presence_plans p WHERE p.id=t.plan_id AND p.owner_id=$1""",owner)
            await pool.execute("UPDATE geo_channel_series SET cursor=400,status='done' WHERE owner_id=$1",owner)
            async def sample():
                tick=perf_counter()
                snapshot=(await geo_channel_series.review(pool,owner,anchor))["progress"]
                assert snapshot["confirmed"]==20000 and snapshot["target_total"]==20000
                return (perf_counter()-tick)*1000
            measured=sorted(await asyncio.gather(*(sample() for _ in range(16))))
            print(f"16 concurrent late-stage progress reads, 20,000 results, p95={measured[-1]:.1f} ms")

    asyncio.run(scenario())


def test_progress_shows_proven_results_and_the_actual_wait_without_enqueuing(monkeypatch):
    from database import db
    from services import geo_channel_series as series, mini_app_presence, operation_bus

    secret="123456:series-status-fixture"
    for key in ("BOT_TOKEN","MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key,secret)
    monkeypatch.setattr(operation_bus,"_enforce_min_plan",AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus,"_enforce_immunity",AsyncMock())
    monkeypatch.setattr("bot.utils.subscription.require_plan",AsyncMock(return_value=True))
    owner=37942912

    async def run():
        async with _series_pool(owner, max_size=10) as pool:
            account=await pool.fetchval("INSERT INTO tg_accounts(owner_id,phone,session_str) "
                                        "VALUES($1,'fixture:series-status','fixture') RETURNING id",owner)
            ids=[]
            for i in range(1,21):
                plan=await db.create_global_presence_plan(
                    pool,owner,"channel","Fixture",None,{"rollout_key":"status-fixture","rollout_wave":i,"count":50},
                    {"account_ids":[account]},status="pending")
                await db.create_global_presence_targets(pool,plan,[
                    {"planned_name":f"Fixture {i}-{j}","selected_account_id":account,"avatar_style":"basic"}
                    for j in range(50)])
                ids.append(plan)
            app=web.Application()
            mini_app_presence.setup_routes(app,pool)
            headers={"Authorization":"Bearer "+make_token(owner,secret)}
            route=f"{BASE}/{ids[0]}/series"
            async with TestClient(TestServer(app)) as client:
                async def read():
                    async with client.get(route,headers=headers) as r:
                        assert r.status==200,await r.text()
                        return await r.json()

                review=(await read())["review"]
                assert review["minimum_gap_seconds"]==19*60 and review["channels"]==1000
                async with client.post(route,headers=headers,json={"action":"start","revision":review["revision"]}) as r:
                    assert r.status==200
                initial=(await read())["progress"]
                assert (initial["phase"],initial["confirmed"],initial["target_total"])==("checking",0,1000)

                await series.advance_due(pool)
                state=await read()
                oid=int(state["series"]["operation_id"])
                assert state["progress"]["confirmed"]==0 and state["progress"]["phase"]=="pending"
                await pool.execute("UPDATE operation_queue SET scheduled_for=now()+interval '1 hour' WHERE id=$1",oid)
                deferred=(await read())["progress"]
                assert deferred["phase"]=="scheduled" and deferred["not_before"]
                await pool.execute("UPDATE operation_queue SET pause_requested=true WHERE id=$1",oid)
                assert (await read())["progress"]["phase"]=="pause_requested"
                await pool.execute("UPDATE operation_queue SET status='paused' WHERE id=$1",oid)
                assert (await read())["progress"]["phase"]=="paused"

                await pool.execute("UPDATE operation_queue SET status='done',finished_at=now(),"
                                   "pause_requested=false WHERE id=$1",oid)
                await pool.execute("UPDATE global_presence_targets SET status='done',result_asset_id=1000+id,"
                                   "avatar_applied=true WHERE plan_id=$1",ids[0])
                waiting=(await read())["progress"]
                assert waiting["phase"]=="spacing" and waiting["not_before"] and waiting["confirmed"]==50
                await pool.execute("UPDATE geo_channel_series SET due_at=now() WHERE owner_id=$1",owner)
                await pool.execute("UPDATE operation_queue SET finished_at=now()-interval '65 seconds' WHERE id=$1",oid)
                reads=await asyncio.gather(*(read() for _ in range(12)))
                assert all(data["progress"]["phase"]=="checking" for data in reads)
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1",owner)==1

                # A duplicate ID and a missing requested avatar must never count as two successes.
                await pool.execute(
                    """UPDATE global_presence_targets SET result_asset_id=(SELECT MIN(result_asset_id)
                         FROM global_presence_targets WHERE plan_id=$1)
                       WHERE id=(SELECT MAX(id) FROM global_presence_targets WHERE plan_id=$1)""",ids[0])
                assert (await read())["progress"]["confirmed"]==49
                await pool.execute(
                    """UPDATE global_presence_targets SET avatar_applied=false
                       WHERE id=(SELECT MIN(id)+1 FROM global_presence_targets WHERE plan_id=$1)""",ids[0])
                missing=(await read())["progress"]
                assert missing["confirmed"]==48 and missing["phase"]=="review"
                await series.advance_due(pool)
                assert (await read())["series"]["status"]=="held"
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1",owner)==1
    asyncio.run(run())


@pytest.mark.parametrize("case", ["eligible", "wrong_type", "wrong_plan", "foreign_owner", "not_private", "string_flag"])
def test_wave_deadline_uses_real_completion_and_checks_operation_identity(monkeypatch, case):
    """An early scheduler check neither restarts the wait nor trusts an unrelated receipt."""
    from database import db
    from services import geo_channel_series as series, operation_bus

    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())
    monkeypatch.setattr("bot.utils.subscription.require_plan", AsyncMock(return_value=True))
    owner = 37943000 + ["eligible", "wrong_type", "wrong_plan", "foreign_owner", "not_private", "string_flag"].index(case)
    family = f"series-deadline-{case}"

    async def run():
        async with _series_pool(
            owner, max_size=8, displaced_owner=owner+9000 if case=="foreign_owner" else None,
        ) as pool:
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                owner, family,
            )
            plans = []
            for i in (1, 2):
                plan = await db.create_global_presence_plan(
                    pool, owner, "channel", "Fixture", None,
                    {"rollout_key": family, "rollout_wave": i, "count": 1},
                    {"account_ids": [account]}, status="pending",
                )
                await db.create_global_presence_targets(pool, plan, [
                    {"planned_name": f"Fixture {i}", "selected_account_id": account},
                ])
                plans.append(plan)
            first, second = plans
            review = (await series.review(pool, owner, first))["review"]
            await series.start(pool, owner, first, review["revision"])
            await series.advance_due(pool)
            oid = await pool.fetchval(
                "SELECT current_op_id FROM geo_channel_series WHERE owner_id=$1 AND family=$2", owner, family,
            )
            assert oid
            await pool.execute(
                "UPDATE global_presence_targets SET status='done',result_asset_id=200000+id WHERE plan_id=$1", first,
            )
            due = await pool.fetchval(
                """UPDATE operation_queue SET status='done',finished_at=now()-interval '58.5 seconds',
                       owner_id=$2, op_type=$3, params=jsonb_build_object('plan_id',$4::int,'geo_series_private',$5::jsonb)
                   WHERE id=$1 RETURNING finished_at+interval '60 seconds'""",
                oid, owner + 9000 if case == "foreign_owner" else owner,
                "bulk_create_channels" if case == "wrong_type" else "global_presence_channel",
                second if case == "wrong_plan" else first,
                {"not_private": "false", "string_flag": '"true"'}.get(case, "true"),
            )
            await pool.execute("UPDATE geo_channel_series SET due_at=now() WHERE owner_id=$1", owner)
            await series.advance_due(pool)
            if case != "eligible":
                assert (await series.review(pool, owner, first))["series"]["status"] == "held"
                assert await pool.fetchval(
                    "SELECT count(*) FROM operation_queue WHERE id<>$2 AND op_type='global_presence_channel' "
                    "AND params->>'plan_id'=$1", str(second), oid,
                ) == 0
                return
            status = await series.review(pool, owner, first)
            assert status["series"]["queued_waves"] == 1
            saved = await pool.fetchval("SELECT due_at FROM geo_channel_series WHERE owner_id=$1", owner)
            print(f"Internal delay beyond minimum gap: {(saved-due).total_seconds():.3f} seconds")
            assert status["progress"]["not_before"] == due.isoformat()
            assert saved == due
            await asyncio.gather(*(series.advance_due(pool) for _ in range(8)))
            assert (await series.review(pool, owner, first))["series"]["queued_waves"] == 1
            # Wait using the same clock as the DB, then race 8 schedulers on the deadline.
            await pool.execute("SELECT pg_sleep(GREATEST(0,extract(epoch FROM $1::timestamptz-clock_timestamp())))", due)
            await asyncio.gather(*(series.advance_due(pool) for _ in range(8)))
            queued = await pool.fetch(
                "SELECT params->>'plan_id' AS plan,created_at FROM operation_queue WHERE owner_id=$1 ORDER BY id", owner,
            )
            assert [r["plan"] for r in queued] == list(map(str, plans))
            assert 0 <= (queued[1]["created_at"] - due).total_seconds() < 2
            print(f"Next wave queued {(queued[1]['created_at']-due).total_seconds()*1000:.1f} ms after legal deadline")
            await series.stop(pool, owner, first)

    asyncio.run(run())
