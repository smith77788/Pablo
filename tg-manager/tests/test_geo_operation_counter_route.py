"""Mounted, explicit-disclosure Geo counters; local signed HTTP and synthetic PG."""
import asyncio
import os
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import geo_plan_counters as counters

_OWNER, _OTHER = 71251, 71252
_KEY = "10101:synthetic-geo-operation-counters-fixture"
_TYPES = ("global_presence_channel", "global_presence_group", "global_presence_bot",
          "global_presence_package", "global_presence_full_package")


def path(op):
    return counters.OPERATION_PATH.format(op_id=op)


def test_default_detail_route_has_no_aggregate_and_auth_gates_explicit_route(monkeypatch):
    from services import mini_app_api
    from services.mini_app_auth import make_token, make_url_ticket

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _KEY)
    pool = AsyncMock()
    pool.fetchrow.side_effect = TimeoutError("sensitive fixture")
    app = web.Application()

    async def default_detail(request):
        return web.json_response({"ok": True})

    app.router.add_get("/api/miniapp/operation/{op_id}", default_detail)
    counters.setup_operation_route(app, pool)
    headers = {"Authorization": "Bearer " + make_token(_OWNER, _KEY, sid="test")}
    ticket = make_url_ticket(_OWNER, _KEY, path(71), sid="test")

    async def run():
        async with TestClient(TestServer(app)) as client:
            for _ in range(3):
                assert (await client.get("/api/miniapp/operation/71", headers=headers)).status == 200
            r = await client.get(path(71), params={"ticket": ticket})
            assert r.status == 401
            assert (await client.get(path(71), headers=headers, params={"plan_id": 9})).status == 400
            assert (await client.get(path(2**31), headers=headers)).status == 400
            pool.fetchrow.assert_not_awaited()
            r = await client.get(path(71), headers=headers)
            assert r.status == 503 and await r.json() == {"ok": False, "error": "counters_unavailable"}
            assert r.headers["Cache-Control"] == "no-store"
            pool.fetchrow.assert_awaited_once()
            assert pool.fetchrow.await_args.args[1:3] == (71, _OWNER)
            pool.execute.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.skipif(not os.getenv("GEO_COUNTERS_TEST_DSN"), reason="disposable PostgreSQL required")
def test_mounted_route_validates_exact_operation_and_plan_owner_in_one_snapshot(monkeypatch):
    from services import mini_app_api
    from services.mini_app_auth import make_token

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _KEY)
    dsn = os.environ["GEO_COUNTERS_TEST_DSN"]
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}

    async def run():
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute("""
                CREATE TEMP TABLE operation_queue
                    (id int PRIMARY KEY, owner_id bigint NOT NULL, op_type text NOT NULL, params jsonb);
                CREATE TEMP TABLE global_presence_plans (id int PRIMARY KEY, owner_id bigint NOT NULL);
                CREATE TEMP TABLE global_presence_targets (
                    plan_id int NOT NULL, status text NOT NULL, result_asset_id bigint,
                    role text, retryable boolean
                );
                CREATE INDEX ON global_presence_targets (plan_id, status);
            """)
            await conn.executemany("INSERT INTO global_presence_plans VALUES($1,$2)", [
                (1, _OWNER), (2, _OTHER), (3, _OWNER),
            ])
            await conn.execute("""
                INSERT INTO global_presence_targets VALUES
                    (1,'done',31315,NULL,true), (1,'done',NULL,NULL,true),
                    (1,'failed',NULL,NULL,false), (1,'pending',NULL,NULL,true),
                    (1,'running',41315,NULL,true), (1,'cancelled',NULL,NULL,true),
                    (2,'done',41415,NULL,true);
            """)
            await conn.executemany("INSERT INTO operation_queue VALUES($1,$2,$3,$4::jsonb)", [
                *[(i, _OWNER, kind, '{"plan_id":1}') for i, kind in enumerate(_TYPES, 71)],
                (76, _OWNER, _TYPES[0], '{"plan_id":"1","other":"unused secret fixture"}'),
                (77, _OWNER, _TYPES[0], '{"plan_id":2}'),             # Cross-owned plan.
                (78, _OTHER, _TYPES[0], '{"plan_id":1}'),             # Cross-owned operation.
                (79, _OWNER, "deploy_network", '{"plan_id":1}'),    # Not a Geo creation.
                (80, _OWNER, _TYPES[0], '{"plan_id":"invalid"}'),
                (81, _OWNER, _TYPES[0], '{"plan_id":"2147483648"}'),
                (82, _OWNER, _TYPES[0], '{"plan_id":"9999999999999999999999999"}'),
                (83, _OWNER, _TYPES[0], '{"plan_id":true}'),
                (84, _OWNER, _TYPES[0], '{"plan_id":3}'),            # Owned empty plan.
                (85, _OTHER, _TYPES[0], '{"plan_id":2}'),
            ])

            class ReadOnly:
                def __init__(self):
                    self.lookups = []

                async def fetchrow(self, sql, *args):
                    assert sql.lstrip().startswith("SELECT")
                    self.lookups.append(args)
                    return await conn.fetchrow(sql, *args)

            gate = ReadOnly()
            app = web.Application()
            counters.setup_operation_route(app, gate)
            async with conn.transaction(readonly=True), TestClient(TestServer(app)) as client:
                def auth(owner):
                    return {"Authorization": "Bearer " + make_token(owner, _KEY, sid="test")}

                for op in range(71, 77):
                    r = await client.get(path(op), headers=auth(_OWNER))
                    assert r.status == 200
                    b = await r.json()
                    assert b["version"] == 1 and b["counters"]["scope"] == "whole_plan"
                    assert b["counters"]["attempt"]["submitted_count"] is None
                    assert b["counters"]["total"] == 6
                    assert b["counters"]["partitions"] == {
                        "created_confirmed": 1, "existing_confirmed": 0, "failed": 1,
                        "pending": 1, "in_progress": 1, "cancelled": 1, "unresolved": 1,
                    }
                    raw = await r.text()
                    assert not any(text in raw for text in ('"op_id"', '"plan_id"', "31315", "unused secret"))
                for op in [77, 78, 79, 80, 81, 82, 83, 99]:
                    r = await client.get(path(op), headers=auth(_OWNER))
                    assert r.status == 404 and await r.json() == {"ok": False, "error": "plan_not_found"}
                for op in [71, 78]:
                    r = await client.get(path(op), headers=auth(_OTHER))
                    assert r.status == 404
                r = await client.get(path(84), headers=auth(_OWNER))
                assert r.status == 200 and (await r.json())["counters"]["total"] == 0
                r = await client.get(path(85), headers=auth(_OTHER))
                assert r.status == 200 and (await r.json())["counters"]["total"] == 1
                assert len(gate.lookups) == 18  # One SQL statement per explicit valid request.
        finally:
            await conn.close()

    asyncio.run(run())
