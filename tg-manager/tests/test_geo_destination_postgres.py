"""Confirmed Geo destinations through signed HTTP and isolated PostgreSQL."""
from __future__ import annotations

import asyncio
import json
import os
from time import perf_counter
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
BASELINE = os.getenv("GEO_DEST_BASELINE") == "1"
OWNER, OTHER = 77148913, 77148914
PLAN = "/api/miniapp/global_presence"
ECOSYSTEM = "/api/miniapp/ecosystem"
pytestmark = pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")


def test_geo_destination_stays_exact_through_confirmation_and_removal(monkeypatch):
    from services import mini_app_api, operation_bus

    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())

    secret = "123456:synthetic-geo-destination"
    monkeypatch.setenv("BOT_TOKEN", secret)

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=4, max_size=10) as pool:
            async def ecosystem(name, owner=OWNER):
                return await pool.fetchval(
                    "INSERT INTO ecosystems(owner_id,name,ecosystem_type) "
                    "VALUES($1,$2,'global_presence') RETURNING id", owner, name,
                )

            chosen = await ecosystem("Подтверждённый")
            recent = await ecosystem("Не выбранный")
            foreign = await ecosystem("Чужой", OTHER)
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) "
                "VALUES($1,'fixture:geo-destination','synthetic') RETURNING id", OWNER,
            )
            existing = await pool.fetchval(
                """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,is_admin)
                   VALUES($1,$2,-10077148913,'Свой','channel',TRUE) RETURNING id""",
                OWNER, account,
            )
            base = {"asset_type": "channel", "custom_cities": "Прага\n\nБрно",
                    "account_ids": [account], "per_city": 1}
            app = web.Application()
            mini_app_api.setup_routes(app, pool)

            async with TestClient(TestServer(app)) as client:
                auth = {"Authorization": "Bearer " + make_token(OWNER, secret)}
                stranger = {"Authorization": "Bearer " + make_token(OTHER, secret)}

                async def request(method, path, *, headers=auth, **opts):
                    async with client.request(method, path, headers=headers, **opts) as response:
                        return response.status, await response.json()

                async def save(name, destination=None, **extra):
                    data = dict(base, name_pattern=name, **extra)
                    if destination is not None:
                        data["ecosystem_id"] = destination
                    return await request("POST", PLAN, json=data)

                def stored(plan_id):
                    return pool.fetchval("SELECT ecosystem_id FROM global_presence_plans WHERE id=$1", plan_id)

                assert (await save("Чужое назначение", foreign))[0] == 404
                status, body = await save("Редакции {{CITY_NAME}}", chosen)
                assert status == 200, body
                plan_id = body["plan_id"]
                assert await stored(plan_id) == (None if BASELINE else chosen)
                plain_status, plain_body = await save("Без проекта {{CITY_NAME}}")
                assert plain_status == 200, plain_body
                plain = plain_body["plan_id"]
                assert await stored(plain) is None
                mixed_extra = {"channel_source": "mixed",
                               "existing_assignments": [{"city_index": 0, "slot": 0, "managed_id": existing}]}
                mixed_status, mixed_body = await save("Смешанный {{CITY_NAME}}", chosen, **mixed_extra)
                assert mixed_status == 200, mixed_body
                mixed = mixed_body["plan_id"]
                assert await stored(mixed) == (None if BASELINE else chosen)
                route = f"{PLAN}/{plan_id}"
                assert (await request("GET", route, headers=stranger))[0] == 404
                assert (await request("DELETE", f"{ECOSYSTEM}/{chosen}", headers=stranger))[0] == 404
                await pool.execute("UPDATE global_presence_plans SET ecosystem_id=NULL WHERE id=$1", plan_id)

                if not BASELINE:
                    from services.geo_destination import attach_geo_members, geo_destination
                    assert (await geo_destination(pool, OWNER, plan_id))["active_id"] == chosen
                    assert (await geo_destination(pool, OWNER, plain))["active_id"] is None
                    assert (await geo_destination(pool, OTHER, plan_id)) is None
                    assert (await request("GET", route))[1]["ecosystem_destination"] == str(chosen)
                    # Model local bookkeeping after completed Telegram work without contacting Telegram.
                    assert await attach_geo_members(pool, OWNER, chosen, "channel", -10077148913, account)
                    assert not await attach_geo_members(pool, OWNER, foreign, "channel", -10077148913, account)
                    assert await pool.fetchval(
                        "SELECT count(*) FROM ecosystem_members WHERE ecosystem_id=$1", chosen,
                    ) == 2
                    assert await pool.fetchval(
                        "SELECT count(*) FROM ecosystem_members WHERE ecosystem_id=$1", recent,
                    ) == 0

                assert (await request("DELETE", f"{ECOSYSTEM}/{chosen}"))[0] == 200
                orphaned = await pool.fetchval(
                    "SELECT count(*) FROM ecosystem_global_presence WHERE ecosystem_id=$1", chosen,
                )
                assert orphaned == (2 if BASELINE else 0)
                assert await stored(plan_id) == (None if BASELINE else chosen)
                assert await pool.fetchval("SELECT count(*) FROM global_presence_targets WHERE plan_id=$1", plan_id) == 2
                mixed_replay_status, _ = await save("Смешанный {{CITY_NAME}}", chosen, **mixed_extra)
                assert mixed_replay_status == (200 if BASELINE else 404)
                if not BASELINE:
                    assert (await request("GET", route))[1]["ecosystem_unavailable"] is True
                    assert (await request("POST", route + "/launch"))[0] == 409
                    assert not await attach_geo_members(pool, OWNER, chosen, "channel", -10077148913, account)
                    assert (await save("Редакции {{CITY_NAME}}"))[1]["plan_id"] != plan_id

                async def waiting(pattern):
                    for _ in range(140):
                        if await pool.fetchval(
                            "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE wait_event_type='Lock' AND query LIKE $1)",
                            pattern,
                        ):
                            return
                        await asyncio.sleep(0.01)
                    raise AssertionError(f"HTTP operation did not reach row lock: {pattern}")

                elapsed = []
                for save_first in [True, False] * 2:
                    target = await ecosystem("Гонка")
                    name = f"Гонка {target} {{CITY_NAME}}"
                    calls = [(lambda: save(name, target), "%SELECT id FROM ecosystems WHERE id=$1%"),
                             (lambda: request("DELETE", f"{ECOSYSTEM}/{target}"), "%DELETE FROM ecosystems WHERE id=$1%")]
                    if not save_first:
                        calls.reverse()
                    start = perf_counter()
                    async with pool.acquire() as hold, hold.transaction():
                        await hold.fetchval("SELECT id FROM ecosystems WHERE id=$1 FOR UPDATE", target)
                        tasks = []
                        for operate, pattern in calls:
                            tasks.append(asyncio.create_task(operate()))
                            await waiting(pattern)
                    results = await asyncio.gather(*tasks)
                    elapsed.append((perf_counter() - start) * 1000)
                    assert [r[0] for r in results] == ([200, 200] if save_first else [200, 404])
                    assert await pool.fetchval(
                        "SELECT count(*) FROM ecosystem_global_presence WHERE ecosystem_id=$1", target,
                    ) == int(save_first and BASELINE)
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                if not BASELINE:
                    assert await pool.fetchval("SELECT to_regclass('idx_ecosystem_global_presence_plan') IS NOT NULL")
                    for launch_first in [True, False]:
                        target = await ecosystem("Запуск и удаление")
                        status, body = await save("Запуск {{CITY_NAME}}", target)
                        assert status == 200
                        launch_route = f"{PLAN}/{body['plan_id']}/launch"
                        target_route = f"{ECOSYSTEM}/{target}"
                        calls = [
                            (lambda: request("POST", launch_route), "%SELECT id FROM ecosystems WHERE id=$1%"),
                            (lambda: request("DELETE", target_route), "%DELETE FROM ecosystems WHERE id=$1%"),
                        ]
                        if not launch_first:
                            calls.reverse()
                        async with pool.acquire() as hold, hold.transaction():
                            await hold.fetchval("SELECT id FROM ecosystems WHERE id=$1 FOR UPDATE", target)
                            tasks = []
                            for operate, pattern in calls:
                                tasks.append(asyncio.create_task(operate()))
                                await waiting(pattern)
                        results = await asyncio.gather(*tasks)
                        assert [r[0] for r in results] == [200, 409]
                        if launch_first:
                            receipt = results[0][1]["operation_id"]
                            assert await pool.fetchval("SELECT id FROM ecosystems WHERE id=$1", target) == target
                            await pool.execute("UPDATE operation_queue SET status='done' WHERE id=$1", int(receipt))
                            assert (await request("DELETE", target_route))[0] == 200
                            assert (await request("POST", launch_route))[1]["operation_id"] == receipt
                        else:
                            assert await pool.fetchval(
                                "SELECT count(*) FROM operation_queue WHERE owner_id=$1 AND params->>'plan_id'=$2",
                                OWNER, str(body["plan_id"]),
                            ) == 0
                    assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 1
                print(f"orphaned={orphaned} mixed_replay_http={mixed_replay_status} slowest_controlled_race_ms={max(elapsed):.1f}")

    asyncio.run(scenario())

@pytest.mark.skipif(BASELINE, reason="проверка нового индекса")
def test_geo_reverse_link_lookup_uses_the_index():
    async def scenario():
        conn = await asyncpg.connect(DSN)
        try:
            tx = conn.transaction()
            await tx.start()
            try:
                await conn.execute("""INSERT INTO ecosystem_global_presence(ecosystem_id,plan_id)
                                      SELECT 92000000+n,94000000+n FROM generate_series(1,60000) n""")
                await conn.execute("ANALYZE ecosystem_global_presence")
                q = ("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT count(*),min(ecosystem_id) "
                     "FROM ecosystem_global_presence WHERE plan_id=94030000")
                indexed = json.loads(await conn.fetchval(q))[0]
                await conn.execute("DROP INDEX idx_ecosystem_global_presence_plan")
                scanned = json.loads(await conn.fetchval(q))[0]
                assert "idx_ecosystem_global_presence_plan" in str(indexed)
                assert "Seq Scan" in str(scanned)
                print(f"reverse_lookup_ms indexed={indexed['Execution Time']} scan={scanned['Execution Time']}")
            finally:
                await tx.rollback()
        finally:
            await conn.close()

    asyncio.run(scenario())
