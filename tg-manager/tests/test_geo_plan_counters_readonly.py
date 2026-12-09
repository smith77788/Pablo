"""Synthetic read-only Geo plan counter proofs (SQL and signed aiohttp)."""
import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
import os
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import geo_plan_counters as counters
from services.geo_existing_channels import EXISTING_ROLE

_OWNER, _OTHER, _PLAN = 71221, 71222, 40
_SECRET = "10001:synthetic-key-for-geo-counter-fixture"
_PATH = f"/api/miniapp/global_presence/{_PLAN}/counters"


def test_denied_calls_never_fetch_plan_rows():
    pool = AsyncMock()

    async def go():
        assert await counters.read_geo_plan_counters(
            pool, owner_id=_OWNER, authenticated_actor_id=_OTHER, plan_id=_PLAN,
        ) is None
        assert await counters.read_geo_plan_counters(
            pool, owner_id=1, authenticated_actor_id=True, plan_id=_PLAN,
        ) is None
        assert await counters.read_geo_plan_counters(
            pool, owner_id=_OWNER, authenticated_actor_id=_OWNER, plan_id=2**31,
        ) is None
        pool.fetchrow.assert_not_awaited()

    asyncio.run(go())


def test_signed_route_rejects_non_bearer_and_fails_closed_on_read_error(monkeypatch):
    from services import mini_app_api
    from services.mini_app_auth import make_token, make_url_ticket

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _SECRET)
    pool = AsyncMock()
    pool.fetchrow.side_effect = OSError("sensitive fixture details must not leave the service")
    app = web.Application()
    app.router.add_get(counters.PATH, counters.make_handler(pool), allow_head=False)
    header = {"Authorization": "Bearer " + make_token(_OWNER, _SECRET, sid="fixture")}
    ticket = make_url_ticket(_OWNER, _SECRET, _PATH, sid="fixture")

    async def go():
        async with TestClient(TestServer(app)) as client:
            assert (await client.get(_PATH, params={"ticket": ticket})).status == 401
            assert (await client.get(_PATH, headers=header, params={"owner_id": _OTHER})).status == 400
            assert (await client.get(_PATH.replace("40", str(2**31)), headers=header)).status == 400
            assert pool.fetchrow.await_count == 0
            r = await client.get(_PATH, headers=header)
            assert r.status == 503 and await r.json() == {"ok": False, "error": "counters_unavailable"}
            assert r.headers["Cache-Control"] == "no-store"
            pool.fetchrow.assert_awaited_once()

    asyncio.run(go())


@pytest.mark.skipif(not os.getenv("GEO_COUNTERS_TEST_DSN"), reason="disposable PostgreSQL required")
def test_readonly_pg_exact_owner_whole_plan_and_ambiguous_evidence(monkeypatch):
    from services import mini_app_api
    from services.mini_app_auth import make_token

    dsn = os.environ["GEO_COUNTERS_TEST_DSN"]
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _SECRET)

    async def go():
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute("""
                CREATE TEMP TABLE global_presence_plans (id int PRIMARY KEY, owner_id bigint NOT NULL);
                CREATE TEMP TABLE global_presence_targets (
                    plan_id int NOT NULL, status text NOT NULL, result_asset_id bigint,
                    role text, retryable boolean, error_message text DEFAULT 'private fixture error'
                );
                CREATE INDEX ON global_presence_targets (plan_id, status);
            """)
            await conn.executemany("INSERT INTO global_presence_plans VALUES ($1,$2)", [
                (_PLAN, _OWNER), (_PLAN + 1, _OWNER), (_PLAN + 2, _OWNER), (_PLAN + 3, _OTHER),
            ])
            await conn.execute("""
                INSERT INTO global_presence_targets(plan_id,status,result_asset_id,retryable)
                SELECT $1, CASE WHEN n<=63 THEN 'done' WHEN n<=66 THEN 'failed' ELSE 'pending' END,
                       CASE WHEN n<=63 THEN 5000+n END, true
                FROM generate_series(1,88) n
            """, _PLAN)
            edge = _PLAN + 1
            await conn.executemany("""
                INSERT INTO global_presence_targets(plan_id,status,result_asset_id,role,retryable)
                VALUES ($1,$2,$3,$4,$5)
            """, [
                (edge, "done", -100123, None, True),
                (edge, "done", 621, EXISTING_ROLE, True),
                (edge, "done", None, None, True),
                (edge, "done", 0, EXISTING_ROLE, True),
                (edge, "pending", 622, None, False),
                (edge, "pending", None, None, True),
                (edge, "running", 623, None, True),
                (edge, "running", None, None, False),
                (edge, "cancelled", None, None, True),
                (edge, "failed", 624, None, False),
                (edge, "unrecognized raw state text", None, None, True),
                (edge, "failed", None, None, None),
                (_PLAN + 3, "done", 992, None, True),
            ])
            async with conn.transaction(readonly=True):
                async def read(plan, owner=_OWNER):
                    return await counters.read_geo_plan_counters(
                        conn, owner_id=owner, authenticated_actor_id=owner, plan_id=plan,
                    )

                before = datetime.now(UTC)
                value = await read(_PLAN)
                assert value.observed_at.endswith("Z")
                first_observed = datetime.fromisoformat(value.observed_at)
                assert before <= first_observed <= datetime.now(UTC)
                assert value.total == 88 and value.ledger_done_or_failed == 66
                assert value.partitions["created_confirmed"] == 63
                assert value.partitions["failed"] == 3
                assert value.partitions["pending"] == 22
                assert (value.scope, value.attempt.state, value.attempt.submitted_count) == (
                    "whole_plan", "not_observed", None,
                )
                assert value.remote_verified is False
                gap = await read(edge)
                assert gap.partitions == {
                    "created_confirmed": 1, "existing_confirmed": 1, "failed": 2,
                    "pending": 1, "in_progress": 2, "cancelled": 1, "unresolved": 4,
                }
                assert sum(gap.partitions.values()) == gap.total == 12
                assert gap.ledger_done_or_failed == 6
                assert gap.unresolved_reasons == {
                    "done_no_asset": 2, "pending_with_asset": 1, "unrecognized": 1,
                }
                assert (gap.failed_with_asset, gap.failed_retry_blocked, gap.in_progress_with_asset) == (1, 1, 1)
                assert (await read(_PLAN + 2)).total == 0
                assert await read(_PLAN + 3) is None
                assert (await read(_PLAN + 3, _OTHER)).total == 1

                app = web.Application()
                app.router.add_get(counters.PATH, counters.make_handler(conn), allow_head=False)
                async with TestClient(TestServer(app)) as client:
                    def header(owner):
                        return {"Authorization": "Bearer " + make_token(owner, _SECRET, sid="fixture")}
                    r = await client.get(_PATH, headers=header(_OWNER))
                    assert r.status == 200
                    payload = (await r.json())["counters"]
                    new_observed = datetime.fromisoformat(payload.pop("observed_at"))
                    assert first_observed < new_observed <= datetime.now(UTC)
                    expected = asdict(value)
                    expected.pop("observed_at")
                    assert payload == expected
                    r = await client.get(_PATH.replace("40", str(edge)), headers=header(_OWNER))
                    assert r.status == 200
                    raw = await r.text()
                    assert not any(x in raw for x in (
                        "private fixture error", "unrecognized raw state", "-100123", '"plan_id"', '"owner_id"',
                    ))
                    denied = await client.get(_PATH, headers=header(_OTHER))
                    absent = await client.get(_PATH.replace("40", "99"), headers=header(_OTHER))
                    assert denied.status == absent.status == 404
                    assert await denied.json() == await absent.json()
        finally:
            await conn.close()

    asyncio.run(go())
