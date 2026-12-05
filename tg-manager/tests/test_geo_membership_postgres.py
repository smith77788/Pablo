"""Restore project links, not Telegram work, on signed HTTP and isolated PostgreSQL."""
from __future__ import annotations

import asyncio
import os
from time import perf_counter

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN")
OWNER, OTHER = 89347161, 89347162
BASE = "/api/miniapp/global_presence"
FIRST_CHANNEL = -9007199254740000
pytestmark = pytest.mark.skipif(not DSN, reason="нужен тестовый PostgreSQL")


def test_geo_membership_review_and_one_local_repair(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import asyncpg
    from services import mini_app_presence
    from services.mini_app_auth import make_token

    secret = "123456:synthetic-geo-members"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setenv("MANAGER_BOT_TOKEN", secret)

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=3, max_size=16) as pool:
            async def ecosystem(name):
                return await pool.fetchval(
                    "INSERT INTO ecosystems(owner_id,name,ecosystem_type) "
                    "VALUES($1,$2,'global_presence') RETURNING id", OWNER, name,
                )

            chosen = await ecosystem("Своя Гео-сеть")
            untouched = await ecosystem("Другая личная экосистема")
            account = await pool.fetchval(
                """INSERT INTO tg_accounts(owner_id,phone,session_str)
                   VALUES($1,'fixture:geo-reconcile','fixture') RETURNING id""", OWNER)
            foreign_account = await pool.fetchval(
                """INSERT INTO tg_accounts(owner_id,phone,session_str)
                   VALUES($1,'fixture:geo-reconcile-other','fixture') RETURNING id""", OTHER)
            plan = await pool.fetchval(
                """INSERT INTO global_presence_plans(owner_id,asset_type,name_pattern,status,ecosystem_id)
                   VALUES($1,'package','Тестовая сеть','done',$2) RETURNING id""", OWNER, chosen)
            await pool.execute(
                "INSERT INTO ecosystem_global_presence (ecosystem_id,plan_id) VALUES($1,$2)", chosen, plan)
            await pool.execute(
                """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type)
                   SELECT $1,$2,$3::bigint+i,'Канал '||i,'channel' FROM generate_series(1,500) AS i""",
                OWNER, account, FIRST_CHANNEL)
            await pool.execute(
                """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,tg_blocked_at)
                   VALUES ($1,$2,$3::bigint-1,'Группа','group',null),
                          ($1,$2,$3::bigint-2,'Заблокированный','channel',now()),
                          ($4,$5,$3::bigint-3,'Чужой','channel',null)""",
                OWNER, account, FIRST_CHANNEL, OTHER, foreign_account)
            await pool.execute(
                """INSERT INTO managed_bots (token,bot_id,username,added_by,deleted_at)
                   VALUES ('1:georeconcile',8800047211,'test_geo_bot',$1,null),
                          ('1:georemoved',8800047212,'test_geo_removed_bot',$1,now())""", OWNER)
            await pool.execute(
                """INSERT INTO global_presence_targets
                      (plan_id,asset_type,planned_name,status,result_asset_id,role,city)
                   SELECT $1,'channel','Канал '||i,'done',$2::bigint+i,
                          CASE WHEN i<250 THEN '__existing_channel' END, 'A'||lpad(i::text,3,'0')
                     FROM generate_series(1,500) AS i""", plan, FIRST_CHANNEL)
            await pool.execute(
                """INSERT INTO global_presence_targets(plan_id,asset_type,status,result_asset_id)
                   VALUES ($1,'group','done',$2::bigint-1),($1,'bot','done',8800047211),
                          ($1,'bot','done',8800047212),($1,'channel','done',$2::bigint-2),
                          ($1,'channel','done',$2::bigint-3),($1,'channel','done',null),
                          ($1,'channel','pending',$2::bigint-4)""", plan, FIRST_CHANNEL)
            await pool.execute(
                """INSERT INTO ecosystem_members(ecosystem_id,owner_id,object_type,object_id)
                   SELECT $1,$2,'channel',$3::bigint+i FROM generate_series(1,100) AS i""",
                chosen, OWNER, FIRST_CHANNEL)
            await pool.execute(
                """UPDATE global_presence_targets
                     SET city='Львів',planned_name='Регіон_100%',planned_username='old_place',
                         final_username='Actual_Place'
                   WHERE plan_id=$1 AND result_asset_id=$2""", plan, FIRST_CHANNEL+500)
            app = web.Application()
            mini_app_presence.setup_routes(app, pool)
            url = f"{BASE}/{plan}"
            repair = url + "/ecosystem/members"

            def auth(uid):
                return {"Authorization": "Bearer " + make_token(uid, secret)}

            async with TestClient(TestServer(app)) as client:
                async def detail(uid=OWNER, offset=0, **filtering):
                    params = {"limit": "2", "offset": str(offset), **filtering}
                    async with client.get(url, params=params, headers=auth(uid)) as r:
                        return r.status, await r.json()

                async def apply(revision, uid=OWNER):
                    async with client.post(repair, json={"revision": revision}, headers=auth(uid)) as r:
                        return r.status, await r.json()

                async def count_links(eco=chosen):
                    return await pool.fetchval("SELECT count(*) FROM ecosystem_members WHERE ecosystem_id=$1", eco)

                async def check_audit():
                    return await pool.fetchval(
                        "SELECT count(*) FROM operation_audit WHERE owner_id=$1 AND action='geo_ecosystem_members_restore'",
                        OWNER)

                t0 = perf_counter()
                status, visible = await detail()
                assert status == 200, visible
                assert len(visible["targets"]) == 2
                assert await count_links() == 100   # A finished Geo target was not necessarily linked.
                if os.getenv("GEO_MEMBER_BASELINE") == "1":
                    assert "ecosystem_membership" not in visible
                    async with client.post(repair, json={"revision": "0"*64}, headers=auth(OWNER)) as r:
                        assert r.status == 404
                    print("baseline: 100 of 502 eligible linked, no repair endpoint")
                    return
                if os.getenv("GEO_SEARCH_BASELINE") == "1":
                    _, before = await detail(q="львів", link="missing")
                    assert before["targets_total"] == 507
                    assert all(t["city"] != "Львів" for t in before["targets"])
                    print("baseline: server ignored search, 507 unfiltered results, first page did not show target")
                    return
                m = visible["ecosystem_membership"]
                print(f"geo membership detail first local sample: {(perf_counter()-t0)*1000:.1f} ms")
                assert (m["linked"], m["missing"], m["unavailable"], m["shared"]) == (100,402,4,False)
                assert [t["ecosystem_link"] for t in visible["targets"]] == ["linked", "linked"]
                later = (await detail(offset=99))[1]["targets"]
                assert [t["ecosystem_link"] for t in later] == ["linked", "missing"]
                for query in ("львів", "РЕГІОН_100%", "@actual_place"):
                    code, filtered = await detail(q=query, link="missing")
                    assert code == 200 and filtered["targets_total"] == 1
                    assert filtered["targets"][0]["result_asset_id_text"] == str(FIRST_CHANNEL+500)
                    assert not filtered["targets_page"]["has_more"]
                assert (await detail(q="@old_place"))[1]["targets_total"] == 0
                assert (await detail(q="Регіон_100"))[1]["targets_total"] == 1
                assert (await detail(link="unavailable"))[1]["targets_total"] == 4
                assert (await detail(link="unknown"))[0] == 400
                assert (await detail(uid=OTHER, q="львів"))[0] == 404
                assert (await detail(OTHER))[0] == 404
                assert (await apply(m["revision"], OTHER))[0] == 404
                assert (await apply("not-confirmed"))[0] == 400

                # Keep the number of missing rows unchanged, but change the set.
                await pool.execute(
                    "UPDATE managed_channels SET tg_blocked_at=now() WHERE owner_id=$1 AND channel_id=$2",
                    OWNER, FIRST_CHANNEL+101)
                await pool.execute(
                    "UPDATE managed_channels SET tg_blocked_at=NULL WHERE owner_id=$1 AND channel_id=$2",
                    OWNER, FIRST_CHANNEL-2)
                assert (await apply(m["revision"]))[0] == 412
                assert await count_links() == 100
                m2 = (await detail())[1]["ecosystem_membership"]
                assert m2["missing"] == m["missing"] and m2["revision"] != m["revision"]
                later = (await detail(offset=99))[1]["targets"]
                assert [t["ecosystem_link"] for t in later] == ["linked", "unavailable"]

                # Force the audit write to fail after inserting all the links;
                # the single transaction must roll back both.
                await pool.execute("""
                  CREATE FUNCTION fail_geo_members_audit() RETURNS trigger LANGUAGE plpgsql AS $$
                  BEGIN RAISE EXCEPTION 'fixture forced audit failure'; END; $$;
                  CREATE TRIGGER fail_geo_members_audit BEFORE INSERT ON operation_audit FOR EACH ROW
                    WHEN (NEW.action='geo_ecosystem_members_restore') EXECUTE FUNCTION fail_geo_members_audit();
                """)
                try:
                    assert (await apply(m2["revision"]))[0] == 503
                    assert await count_links()==100 and await check_audit()==0
                finally:
                    await pool.execute("DROP TRIGGER fail_geo_members_audit ON operation_audit")

                # Shared destination, including a share whose FK lock has not
                # yet released: never silently broaden a shared space.
                async with pool.acquire() as conn:
                    async with conn.transaction():
                        await conn.execute(
                            """INSERT INTO ecosystem_members(ecosystem_id,owner_id,object_type,object_id)
                               VALUES($1,$2,'account',$3)""", chosen, OTHER, foreign_account)
                        blocked = asyncio.create_task(apply(m2["revision"]))
                        await asyncio.sleep(.05)
                        assert not blocked.done()
                    assert (await blocked)[0] == 412
                assert await count_links()==101 and await check_audit()==0
                assert (await detail())[1]["ecosystem_membership"]["shared"] is True
                await pool.execute("DELETE FROM ecosystem_members WHERE ecosystem_id=$1 AND owner_id=$2", chosen, OTHER)

                t0 = perf_counter()
                copies = await asyncio.gather(*(apply(m2["revision"]) for _ in range(12)))
                assert all(status==200 for status,_ in copies), copies
                assert sorted(data["added"] for _,data in copies)==[0]*11+[402]
                assert await count_links()==502 and await count_links(untouched)==0
                assert await check_audit()==1
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1",OWNER)==0
                assert await pool.fetchval("SELECT count(*) FROM global_presence_targets WHERE plan_id=$1",plan)==507
                m3 = (await detail())[1]["ecosystem_membership"]
                assert (m3["linked"],m3["missing"],m3["unavailable"]) == (502,0,4)
                assert (await detail(q="львів", link="missing"))[1]["targets_total"] == 0
                assert (await detail(q="львів", link="linked"))[1]["targets_total"] == 1
                print(f"402 links, twelve parallel confirmations: {(perf_counter()-t0)*1000:.1f} ms")

    asyncio.run(scenario())


def test_geo_paging_does_not_skip_live_targets_and_reads_one_snapshot(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import asyncpg
    from services import mini_app_presence, operation_bus
    from services.mini_app_auth import make_token

    secret = "123456:synthetic-geo-pages"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setenv("MANAGER_BOT_TOKEN", secret)

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=6) as pool:
            plan = await pool.fetchval(
                """INSERT INTO global_presence_plans(owner_id,asset_type,name_pattern,status)
                   VALUES($1,'channel','Live plan','running') RETURNING id""", OWNER)
            await pool.execute(
                """INSERT INTO global_presence_targets(plan_id,asset_type,status,city,planned_name)
                   SELECT $1,'channel',CASE WHEN i<=100 THEN 'pending' ELSE 'running' END,
                          'City '||lpad(i::text,3,'0'), 'Fixture'
                     FROM generate_series(1,500) i""", plan)
            simulate_update = False
            base_operation = operation_bus.get_presence_creation_operation

            async def concurrent_progress(conn, owner, plan_id):
                nonlocal simulate_update
                if simulate_update:
                    simulate_update = False
                    # Deliberately commit after the summary was read, before the page is read.
                    await asyncio.wait_for(pool.execute(
                        "UPDATE global_presence_targets SET status='done' WHERE plan_id=$1 AND city='City 001'",
                        plan_id,
                    ), timeout=2)
                return await base_operation(conn, owner, plan_id)

            monkeypatch.setattr(operation_bus, "get_presence_creation_operation", concurrent_progress)
            app = web.Application()
            mini_app_presence.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                async def detail(offset=0, uid=OWNER, **filtering):
                    async with client.get(
                        f"{BASE}/{plan}", params={"limit": "100", "offset": str(offset), **filtering},
                        headers={"Authorization": "Bearer " + make_token(uid, secret)},
                    ) as r:
                        return r.status, await r.json()

                assert (await detail(uid=OTHER))[0] == 404
                info = (await detail())[1]
                seen = [t["id"] for t in info["targets"]]
                await pool.execute(
                    """UPDATE global_presence_targets SET status='done'
                       WHERE plan_id=$1 AND city BETWEEN 'City 101' AND 'City 200'""", plan)
                for offset in range(100, 500, 100):
                    page = (await detail(offset))[1]
                    seen += [t["id"] for t in page["targets"]]
                    assert page["targets_total"] == 500
                simulate_update = True
                code, split = await detail()
                assert code == 200
                city1 = next(t for t in split["targets"] if t["city"] == "City 001")
                print(f"{len(set(seen))} unique out of {len(seen)} Geo rows after a hundred status changes")
                if os.getenv("GEO_PAGING_BASELINE") == "1":
                    # Old status sorting moved a formerly pending row out of the first page.
                    assert len(set(seen)) == 400
                    assert split["dressing"]["done"] == 100 and city1["status"] == "done"
                    return
                assert len(seen) == len(set(seen)) == 500
                assert split["dressing"]["done"] == 100 and split["dressing"]["pending"] == 100
                assert city1["status"] == "pending"
                fresh = (await detail())[1]
                assert fresh["dressing"]["done"] == 101 and fresh["dressing"]["pending"] == 99
                assert fresh["targets"][0]["status"] == "done"

                earlier = (await detail(q="Fixture"))[1]["targets_page"]["revision"]
                assert (await detail(100, q="fixture"))[1]["targets_page"]["revision"] == earlier
                await pool.execute(
                    "UPDATE global_presence_targets SET planned_name='Different' WHERE plan_id=$1 AND city='City 001'",
                    plan,
                )
                changed = (await detail(100, q="Fixture"))[1]
                assert changed["targets_page"]["revision"] != earlier and changed["targets_total"] == 499

    asyncio.run(scenario())
