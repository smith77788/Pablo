"""Сохранение Гео-плана и подтверждённой экосистемы одним действием."""
from __future__ import annotations

import asyncio
import os
from time import perf_counter

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
BASELINE = os.getenv("GEO_LINK_BASELINE") == "1"
OWNER = 87253317
OTHER = OWNER + 1
PATH = "/api/miniapp/global_presence"


@pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")
def test_confirmed_destination_is_atomic_and_defines_repeat(monkeypatch):
    from services import mini_app_api

    secret = "123456:synthetic-geo-ecosystem"
    monkeypatch.setenv("BOT_TOKEN", secret)
    auth = {"Authorization": "Bearer " + make_token(OWNER, secret)}

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=12) as pool:
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'test:geo-ecosystem','x') RETURNING id",
                OWNER,
            )
            async def area(owner, name):
                return await pool.fetchval(
                    "INSERT INTO ecosystems(owner_id,name) VALUES($1,$2) RETURNING id", owner, name,
                )
            west, east, foreign, outage = await asyncio.gather(
                area(OWNER, "Запад"), area(OWNER, "Восток"), area(OTHER, "Чужая"), area(OWNER, "Сбой"),
            )
            # Stand-in for a failed link write after inserting the plan and its targets.
            await pool.execute(f"""
                CREATE FUNCTION fixture_geo_link_failure() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.ecosystem_id = {outage:d} THEN RAISE EXCEPTION 'synthetic link failure'; END IF;
                    RETURN NEW;
                END $$;
                CREATE TRIGGER fixture_geo_link_failure BEFORE INSERT ON ecosystem_global_presence
                    FOR EACH ROW EXECUTE FUNCTION fixture_geo_link_failure();
            """)
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            body = {"asset_type": "channel", "name_pattern": "Фикстура {{CITY_NAME}}",
                    "custom_cities": "Прага\n\nБрно", "account_ids": [account]}
            try:
                async with TestClient(TestServer(app)) as client:
                    async def save(name, ecosystem_id=None):
                        data = dict(body, name_pattern=name)
                        if ecosystem_id is not None:
                            data["ecosystem_id"] = ecosystem_id
                        start = perf_counter()
                        async with client.post(PATH, headers=auth, json=data) as response:
                            return response.status, await response.json(), (perf_counter() - start) * 1000

                    async def plans():
                        return await pool.fetchval("SELECT count(*) FROM global_presence_plans WHERE owner_id=$1", OWNER)

                    denied = await save("Чужая экосистема", foreign)
                    assert denied[0] == 404, denied
                    assert await plans() == (1 if BASELINE else 0)
                    if not BASELINE:
                        assert (await save("Неверная", True))[0] == 400

                    existing = await plans()
                    failed = await save("Ошибка записи связи", outage)
                    assert failed[0] == (200 if BASELINE else 500), failed
                    assert await plans() - existing == (1 if BASELINE else 0)
                    rows_after_denial_and_failure = await plans()

                    same = await asyncio.gather(*(save("Новая сеть", west) for _ in range(12)))
                    assert all(status == 200 and data["targets"] == 2 for status, data, _ in same)
                    first, = {data["plan_id"] for _, data, _ in same}
                    second = (await save("Новая сеть", east))[1]["plan_id"]
                    alone = (await save("Новая сеть"))[1]["plan_id"]
                    assert len({first, second, alone}) == (1 if BASELINE else 3)
                    assert (await save("Новая сеть", west))[1]["plan_id"] == first

                    edges = await pool.fetch(
                        "SELECT ecosystem_id,plan_id FROM ecosystem_global_presence WHERE ecosystem_id=ANY($1::bigint[])",
                        [west, east, foreign, outage],
                    )
                    assert {(e["ecosystem_id"], e["plan_id"]) for e in edges} == {(west, first), (east, second)}
                    targets = await pool.fetchval("SELECT count(*) FROM global_presence_targets WHERE plan_id=$1", first)
                    assert targets == 2
                    assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                    slowest = max(ms for _, _, ms in same)
                    print(f"destination isolation={len({first, second, alone})}/3; failed or denied orphan plans="
                          f"{rows_after_denial_and_failure}; 12 repeats max={slowest:.2f} ms")
            finally:
                await pool.execute("DROP TRIGGER fixture_geo_link_failure ON ecosystem_global_presence")
                await pool.execute("DROP FUNCTION fixture_geo_link_failure()")
                await pool.execute("DELETE FROM ecosystem_global_presence WHERE ecosystem_id=ANY($1::bigint[])",
                                   [west, east, foreign, outage])
                await pool.execute("DELETE FROM global_presence_plans WHERE owner_id=$1", OWNER)
                await pool.execute("DELETE FROM ecosystems WHERE id=ANY($1::bigint[])", [west, east, foreign, outage])
                await pool.execute("DELETE FROM tg_accounts WHERE id=$1", account)

    asyncio.run(scenario())
