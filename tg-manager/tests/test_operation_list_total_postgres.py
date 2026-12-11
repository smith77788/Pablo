"""Exact Mini App list totals from the same grouped status snapshot."""
import asyncio
import json
import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from services import mini_app_api, mini_app_operations

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")


@pytest.mark.skipif(not DSN, reason="disposable PostgreSQL required")
def test_grouped_total_matches_exact_owner_project_filter_and_pagination(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _: 42)

    async def scenario():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("""
                CREATE TEMP TABLE network_instances (id int PRIMARY KEY, owner_id bigint);
                CREATE TEMP TABLE operation_queue (
                    id int PRIMARY KEY, owner_id bigint, op_type text, status text,
                    params jsonb, result jsonb, label text, total_items int, done_items int,
                    retry_count int, error_msg text, last_error text, pause_requested boolean,
                    created_at timestamptz NOT NULL, started_at timestamptz,
                    finished_at timestamptz, scheduled_for timestamptz,
                    journal_pruned boolean NOT NULL DEFAULT FALSE -- v247
                );
                CREATE TEMP TABLE operation_log (op_id int, status text, target text);
                INSERT INTO network_instances VALUES (10, 42), (20, 42), (30, 99);
                INSERT INTO operation_queue
                    (id, owner_id, op_type, status, params, label, created_at)
                VALUES
                  (1,42,'mass_publish','done','{"project_id":10}','Needle',now()),
                  (2,42,'deploy_network','failed','{"instance_id":10}','Needle',now()),
                  (3,42,'mass_publish','pending','{"project_id":10}','Needle',now()),
                  (4,42,'mass_publish','running','{"project_id":10}','Needle',now()),
                  (5,42,'mass_publish','paused','{"project_id":10}','Needle',now()),
                  (6,42,'mass_publish',NULL,'{"project_id":10}','Needle',now()),
                  (7,42,'mass_publish','done','{"project_id":10}','Needle',now()-interval '10 days'),
                  (8,42,'mass_publish','done','{"project_id":10}','Unrelated',now()),
                  (9,42,'mass_publish','done','{"project_id":20}','Needle',now()),
                 (10,99,'mass_publish','done','{"project_id":10}','Needle',now()),
                 (11,42,'mass_publish','cancelled','{"project_id":10}','Needle',now());
            """)

            class Observed:
                grouped_outage = False
                page_outage = False
                total_outage = False

                def __init__(self):
                    self.reads = []

                async def fetch(self, query, *args):
                    self.reads.append(query)
                    if self.grouped_outage and "GROUP BY status" in query:
                        raise asyncpg.PostgresConnectionError("fixture: grouped count unavailable")
                    if self.page_outage and "ORDER BY oq.created_at" in query:
                        raise asyncpg.PostgresConnectionError("synthetic private database detail")
                    if self.total_outage and "NULL::text AS _counts" in query:
                        raise asyncpg.PostgresConnectionError("synthetic private database detail")
                    return await conn.fetch(query, *args)

                async def fetchval(self, query, *args):
                    self.reads.append(query)
                    return await conn.fetchval(query, *args)

            pool = Observed()
            app = web.Application()
            mini_app_operations.setup_routes(app, pool)
            route = next(r for r in app.router.routes()
                         if r.method == "GET" and r.resource.canonical == "/api/miniapp/operations")

            async def get(params, *, status=200, calls=3, fallback=False):
                pool.reads.clear()
                response = await route.handler(make_mocked_request(
                    "GET", "/api/miniapp/operations" + params))
                assert response.status == status
                assert len(pool.reads) == calls
                assert any("NULL::text AS _counts" in sql
                           for sql in pool.reads) == fallback
                return json.loads(response.text)

            filt = "?project_id=10&days=7&q=Needle"
            unfiltered = await get(filt)
            assert unfiltered["total"] == 7
            assert unfiltered["counts"] == {
                "done": 1, "failed": 1, "pending": 1, "running": 1, "paused": 1,
                "None": 1, "cancelled": 1,
            }
            assert {v["id"] for v in unfiltered["operations"]} == {1, 2, 3, 4, 5, 6, 11}
            active = await get(filt + "&status=active&limit=1&offset=0")
            assert active["total"] == 2 and active["page"]["has_more"]
            active_last = await get(filt + "&status=active&limit=1&offset=1")
            assert active_last["total"] == 2 and not active_last["page"]["has_more"]
            assert {active["operations"][0]["id"], active_last["operations"][0]["id"]} == {3, 4}
            typed = await get(filt + "&status=failed&op_type=deploy_network")
            assert typed["total"] == 1 and typed["operations"][0]["id"] == 2
            absent_status = await get(filt + "&status=failed&op_type=mass_publish")
            assert absent_status["total"] == 0 and absent_status["operations"] == []
            verified_empty = await get("?project_id=10&q=NoMatchingTitle")
            assert verified_empty["total"] == 0 and verified_empty["counts"] == {}
            offset_exhausted = await get(filt + "&offset=100")
            assert offset_exhausted["total"] == 7 and not offset_exhausted["page"]["has_more"]
            assert (await get("?limit=1", calls=2))["total"] == 10
            await get("?project_id=30", status=404, calls=1)
            pool.grouped_outage = True
            recovered = await get(filt + "&status=active&limit=1", calls=4, fallback=True)
            assert recovered["total"] == 2 and recovered["counts"] == {} and recovered["page"]["has_more"]

            pool.total_outage = True
            unavailable = await get(filt, status=503, calls=4, fallback=True)
            assert "operations" not in unavailable and "private database" not in str(unavailable)
            pool.grouped_outage = False
            pool.page_outage = True
            unavailable = await get(filt, status=503, calls=4, fallback=True)
            assert "operations" not in unavailable and "private database" not in str(unavailable)
        finally:
            await conn.close()

    asyncio.run(scenario())
