"""Signed synthetic HTTP + PostgreSQL fixtures for the owner lifecycle KPI."""
import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operation_timing, owner_sessions
from services.mini_app_auth import make_token, make_url_ticket

_PATH = mini_app_operation_timing.PATH
_TEST_KEY = "100001:synthetic-signature-key-for-kpi-fixture"
_START = datetime(2026, 1, 1, tzinfo=UTC)
_END = _START + timedelta(days=1)
_WINDOW = {"start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00Z"}


def auth(uid=71, sid="time-session"):
    return {"Authorization": "Bearer " + make_token(uid, _TEST_KEY, sid=sid)}


def app_for(pool):
    app = web.Application()
    mini_app_operation_timing.setup_routes(app, pool)
    return app


def test_signed_scope_strict_query_and_invalid_or_revoked_auth(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _TEST_KEY)
    monkeypatch.setattr(owner_sessions, "_REVOKED", {"ended"})
    pool = AsyncMock()
    ticket = make_url_ticket(71, _TEST_KEY, _PATH, sid="time-session")

    async def go():
        async with TestClient(TestServer(app_for(pool))) as client:
            for headers, query, expected in [
                ({}, _WINDOW, 401),
                ({}, _WINDOW | {"ticket": ticket}, 401),
                ({"Authorization": "Bearer broken"}, _WINDOW | {"ticket": ticket}, 401),
                (auth(sid="ended"), _WINDOW, 401),
                (auth(), _WINDOW | {"owner_id": "72"}, 400),
                (auth(), _WINDOW | {"days": "7"}, 400),
                (auth(), {"days": "31"}, 400),
                (auth(), {"days": "07"}, 400),
                (auth(), {"days": "7", "start": _WINDOW["start"]}, 400),
                ({}, {"days": "7"}, 401),
                (auth(), _WINDOW | {"ticket": ticket}, 400),
                (auth(), _WINDOW | {"limit": "1001"}, 400),
                (auth(), _WINDOW | {"limit": "+2"}, 400),
                (auth(), _WINDOW | {"end": "2026-03-01T00:00:00Z"}, 400),
                (auth(), _WINDOW | {"end": "2026-01-01T00:00:00Z"}, 400),
                (auth(), _WINDOW | {"start": "2026-01-01"}, 400),
                (auth(), _WINDOW | {"start": "2026-01-01T00:00:00+00:00"}, 400),
            ]:
                response = await client.get(_PATH, headers=headers, params=query)
                assert response.status == expected, (query, str(response.url), await response.text())
            # Literal query preserves duplicates; TestClient params may collapse them.
            repeated = _PATH + "?start=2026-01-01T00:00:00Z&end=2026-01-02T00:00:00Z&limit=5&limit=10"
            assert (await client.get(repeated, headers=auth())).status == 400
            assert (await client.get(_PATH + "?days=1&days=7", headers=auth())).status == 400
            assert (await client.head(_PATH, headers=auth(), params=_WINDOW)).status == 405
        pool.fetch.assert_not_awaited()

    asyncio.run(go())


def test_relative_window_is_server_clocked_and_owner_bound(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _TEST_KEY)
    pool = AsyncMock()
    pool.fetch.return_value = []

    async def go():
        async with TestClient(TestServer(app_for(pool))) as client:
            for days in (1, 7, 30):
                before = datetime.now(UTC)
                r = await client.get(_PATH, headers=auth(72), params={"days": str(days), "limit": "1000"})
                assert r.status == 200
                assert r.headers["Cache-Control"] == "no-store"
                sample = (await r.json())["sample"]
                start = datetime.fromisoformat(sample["window_start"])
                end = datetime.fromisoformat(sample["window_end"])
                assert end - start == timedelta(days=days)
                assert before <= end <= datetime.now(UTC)
                assert end == datetime.fromisoformat(sample["observed_at"])
                assert pool.fetch.await_args.args[1:] == (72, start, end, 1001)
                assert sample["count"] == 0
        pool.execute.assert_not_awaited()

    asyncio.run(go())


def test_storage_failure_returns_503_without_raw_failure_or_fake_empty(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _TEST_KEY)
    pool = AsyncMock()
    pool.fetch.side_effect = OSError("fixture-sensitive-database-message")

    async def go():
        async with TestClient(TestServer(app_for(pool))) as client:
            r = await client.get(_PATH, headers=auth(), params=_WINDOW | {"limit": "30"})
            assert r.status == 503
            assert r.headers["Cache-Control"] == "no-store"
            assert await r.json() == {"ok": False, "error": "timing_unavailable"}
        assert pool.fetch.await_args.args[1:] == (71, _START, _END, 31)
        pool.execute.assert_not_awaited()

    asyncio.run(go())


@pytest.mark.skipif(not os.getenv("OP_OWNER_TIMING_TEST_DSN"), reason="disposable PostgreSQL required")
def test_http_kpi_separates_success_failure_and_cancelled_by_type_size_status(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _TEST_KEY)

    async def go():
        pool = await asyncpg.create_pool(
            os.environ["OP_OWNER_TIMING_TEST_DSN"], min_size=1, max_size=1,
        )
        try:
            # The entire private miniature schema stays in a dedicated disposable cluster.
            await pool.execute("""
                CREATE TABLE operation_queue (
                    id bigint PRIMARY KEY, owner_id bigint NOT NULL, op_type text NOT NULL,
                    status text NOT NULL, created_at timestamptz NOT NULL, scheduled_for timestamptz,
                    started_at timestamptz, finished_at timestamptz,
                    total_items integer, retry_count integer DEFAULT 0, revive_count integer DEFAULT 0,
                    revive_total integer DEFAULT 0, revive_mark integer DEFAULT 0,
                    requires_approval boolean DEFAULT false, approved_at timestamptz,
                    pause_requested boolean DEFAULT false,
                    params jsonb DEFAULT '{"private":"fixture-payload-must-not-leak"}'::jsonb,
                    result jsonb
                );
                CREATE INDEX ON operation_queue(owner_id, created_at DESC);
            """)
            inserts = [
                (100001, 71, "deploy_network", "done", 1, 2, 11, 0, None),
                (100002, 71, "deploy_network", "failed", 1, 2, 201, 1, None),
                (100003, 71, "deploy_network", "cancelled", 1, None, 31, 0, None),
                (100004, 71, "deploy_network", "done", 24, 12, 32, 0, 8),
                (100005, 71, "deploy_network", "partial", 24, 5, 51, 0, None),
                (100006, 71, "deploy_network", "running", 24, 2, None, 0, None),
                (100007, 72, "contacts_sync", "done", 1000, 1, 2000, 0, None),
                (100008, 71, "raw-unknown-type", "hidden-raw-status", 2, 1, 2000, 0, None),
                (100009, 71, "deploy_network", "cancelled", 1, 7, 45, 0, None),
            ]
            def ts(val):
                return None if val is None else _START + timedelta(seconds=val)
            await pool.executemany("""
                INSERT INTO operation_queue (id,owner_id,op_type,status,total_items,
                   created_at,started_at,finished_at,retry_count,scheduled_for)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
            """, [(*row[:5], _START, ts(row[5]), ts(row[6]), row[7], ts(row[8]))
                  for row in inserts])
            # Emulate the worker's write preserving the earlier cancellation timestamp.
            await pool.execute("""
                UPDATE operation_queue SET finished_at=COALESCE(finished_at,$1), result=$2::jsonb
                WHERE id=100009
            """, ts(600), '{"proof":"fixture-final-result-must-not-leak"}')
            async with TestClient(TestServer(app_for(pool))) as client:
                r = await client.get(_PATH, headers=auth(), params=_WINDOW)
                assert r.status == 200
                body = await r.json()
                cohorts = {(o["type"], o["size"], o["status"]): o for o in body["cohorts"]}
                assert set(cohorts) == {
                    ("deploy_network", "single_or_empty", status)
                    for status in ("done", "failed", "cancelled")
                } | {("deploy_network", "21_to_100", status) for status in ("done", "partial", "running")}
                single_done = cohorts["deploy_network", "single_or_empty", "done"]
                assert single_done["successful_elapsed"]["p95_ms"] == 11000
                assert single_done["enqueue_to_claim"]["p95_ms"] == 2000
                assert single_done["claim_to_terminal"]["p95_ms"] == 9000
                failed = cohorts["deploy_network", "single_or_empty", "failed"]
                assert failed["terminal_elapsed"]["p95_ms"] == 201000
                assert failed["successful_elapsed"] is None and failed["queue_proxy_excluded"] == 1
                assert failed["queue_exclusions"] == {"retry_or_revive": 1}
                cancelled = cohorts["deploy_network", "single_or_empty", "cancelled"]
                assert cancelled["count"] == 2
                assert cancelled["terminal_elapsed"]["p95_ms"] is None
                assert cancelled["terminal_elapsed"]["unobserved_reasons"] == {
                    "cancellation_closure_not_recorded": 2,
                }
                recorded = cancelled["recorded_cancellation_elapsed"]
                assert recorded["observed"] == 2
                assert (recorded["p50_ms"], recorded["p95_ms"]) == (31000, 45000)
                assert cancelled["cancel_receipt_elapsed"]["observed"] == 0
                assert cancelled["cancel_receipt_elapsed"]["unobserved"] == 2
                assert cancelled["cancel_marker_to_receipt"]["p50_ms"] is None
                assert single_done["recorded_cancellation_elapsed"] is None
                assert single_done["cancel_receipt_elapsed"] is None
                assert cancelled["successful_elapsed"] is None
                assert cancelled["claim_to_terminal"]["observed"] == 0
                scheduled = cohorts["deploy_network", "21_to_100", "done"]
                assert scheduled["successful_elapsed"]["p95_ms"] == 32000
                assert scheduled["recorded_schedule_to_claim"]["p95_ms"] == 4000
                assert scheduled["queue_proxy_excluded"] == 1
                assert scheduled["queue_exclusions"] == {"scheduled": 1}
                assert cohorts["deploy_network", "21_to_100", "partial"]["successful_elapsed"] is None
                assert cohorts["deploy_network", "21_to_100", "running"]["terminal_elapsed"]["observed"] == 0
                assert body["sampled_registered_type_count"] == 1
                assert body["sample"]["unknown_type_count"] == 1
                assert body["sample"]["preceding_window_end"] == _WINDOW["start"]
                assert body["status_counts"]["unrecognized"] == 1
                assert not body["sample"]["truncated"]
                assert "Telegram-specific timing is not recorded" in body["definitions"]["telegram"]
                text = await r.text()
                for value in ("raw-unknown-type", "hidden-raw-status", "fixture-payload", "fixture-final-result", '"id"', '"owner_id"'):
                    assert value not in text
                other = await client.get(_PATH, headers=auth(72), params=_WINDOW)
                assert [o["type"] for o in (await other.json())["cohorts"]] == ["contacts_sync"]
                tiny = await client.get(_PATH, headers=auth(), params=_WINDOW | {"limit": "3"})
                assert (await tiny.json())["sample"]["truncated"]

                await pool.execute("""
                    INSERT INTO operation_queue(id,owner_id,op_type,status,created_at,
                       started_at,finished_at,total_items,params)
                    VALUES(100019,71,'deploy_network','done',$1,$2,$3,1,
                           '{"retry_of_op":20016,"private":"fixture-retry-evidence"}'::jsonb)
                """, _START, ts(600), ts(631))
                retry = await client.get(_PATH, headers=auth(), params=_WINDOW)
                assert retry.status == 200
                data = await retry.json()
                done = next(o for o in data["cohorts"] if
                            (o["type"], o["size"], o["status"]) == ("deploy_network", "single_or_empty", "done"))
                assert done["count"] == 2
                assert done["successful_elapsed"]["p95_ms"] == 631000
                assert done["queue_proxy"]["p95_ms"] == 2000
                assert done["queue_proxy_excluded"] == 1
                assert done["queue_exclusions"] == {"retry_or_revive": 1}
                assert "fixture-retry-evidence" not in await retry.text()
                assert "20016" not in await retry.text()

        finally:
            await pool.close()

    asyncio.run(go())


@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="migrated disposable PostgreSQL required")
def test_signed_route_reads_the_written_cancel_receipt_not_the_request_marker(monkeypatch):
    from urllib.parse import urlsplit

    from services import op_worker, operation_bus

    dsn = os.environ["INFRAGRAM_TEST_DSN"]
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _TEST_KEY)
    owner, other, accepted_owner = 912322084, 912322085, 912322086
    monkeypatch.setattr(op_worker, "_announce_op_outcome", AsyncMock())

    async def go():
        async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
            began = datetime.now(UTC) - timedelta(minutes=5)
            marker = began + timedelta(seconds=15)
            oid, waiting, foreign = [
                await pool.fetchval(
                    """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,created_at,finished_at)
                       VALUES($1,'reclassify_channels','cancelled','{}'::jsonb,5,$2,$3) RETURNING id""",
                    uid, began, marker,
                ) for uid in (owner, owner, other)
            ]
            queued = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,created_at)
                   VALUES($1,'reclassify_channels','pending','{}'::jsonb,5,$2) RETURNING id""",
                accepted_owner, began,
            )
            try:
                assert await operation_bus.cancel(pool, queued, accepted_owner)
                await pool.execute(
                    """UPDATE operation_queue SET result=
                         '{"status":"cancelled","ok":1,"failed":0,"total":1,"summary":"fixture-secret"}'::jsonb
                       WHERE id=ANY($1::int[])""",
                    [oid, foreign],
                )
                async with TestClient(TestServer(app_for(pool))) as client:
                    r = await client.get(_PATH, params={"days":"1"}, headers=auth(owner))
                    assert r.status == 200
                    cohort, = (await r.json())["cohorts"]
                    assert cohort["count"] == 2
                    assert cohort["recorded_cancellation_elapsed"]["p50_ms"] == 15_000
                    assert cohort["terminal_elapsed"]["observed"] == 0
                    assert cohort["successful_elapsed"] is None
                    recorded = cohort["cancel_receipt_elapsed"]
                    lag = cohort["cancel_marker_to_receipt"]
                    assert recorded["observed"] == lag["observed"] == 1
                    assert recorded["unobserved"] == lag["unobserved"] == 1
                    assert lag["p50_ms"] > 0
                    assert recorded["p50_ms"] == lag["p50_ms"] + 15_000
                    assert "fixture-secret" not in await r.text()
                    accepted = await client.get(_PATH, params={"days":"1"}, headers=auth(accepted_owner))
                    assert accepted.status == 200
                    single, = (await accepted.json())["cohorts"]
                    assert single["status"] == "cancelled" and single["count"] == 1
                    assert single["recorded_cancellation_elapsed"]["observed"] == 1
                    assert single["cancel_receipt_elapsed"]["observed"] == 1
                    assert single["cancel_marker_to_receipt"]["observed"] == 1
            finally:
                await pool.execute(
                    "DELETE FROM operation_queue WHERE id=ANY($1::int[])", [oid, waiting, foreign, queued])

    asyncio.run(go())


@pytest.mark.skipif(not os.getenv("OP_OWNER_TIMING_TEST_DSN"), reason="disposable PostgreSQL required")
def test_adjacent_signed_windows_assign_boundary_receipt_once(monkeypatch):
    """A receipt at the exact split appears only in the right window."""
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _TEST_KEY)
    middle = _START + timedelta(microseconds=3)
    end = _START + timedelta(microseconds=8)

    def iso(dt):
        return dt.isoformat().replace("+00:00", "Z")

    async def go():
        async with asyncpg.create_pool(os.environ["OP_OWNER_TIMING_TEST_DSN"], min_size=1, max_size=1) as pool:
            async with pool.acquire() as conn:
                await conn.execute("""
                    CREATE TEMP TABLE operation_queue (
                        id bigint PRIMARY KEY, owner_id bigint NOT NULL, op_type text NOT NULL,
                        status text NOT NULL, created_at timestamptz NOT NULL, scheduled_for timestamptz,
                        started_at timestamptz, finished_at timestamptz, total_items integer,
                        cancel_receipt_confirmed_at timestamptz, retry_count integer DEFAULT 0,
                        revive_count integer DEFAULT 0, revive_total integer DEFAULT 0,
                        revive_mark integer DEFAULT 0, requires_approval boolean DEFAULT false,
                        approved_at timestamptz, pause_requested boolean DEFAULT false, params jsonb DEFAULT '{}'::jsonb
                    )
                """)
                await conn.executemany("""
                    INSERT INTO operation_queue(id,owner_id,op_type,status,created_at,total_items)
                    VALUES($1,$2,'check_accounts_health',$3,$4,1)
                """, [(101, 71, "pending", _START), (102, 71, "running", middle),
                      (103, 71, "running", end), (104, 72, "pending", middle)])
            async with TestClient(TestServer(app_for(pool))) as client:
                for start, stop, expected in [(_START, middle, "pending"), (middle, end, "running")]:
                    response = await client.get(_PATH, headers=auth(), params={
                        "start": iso(start), "end": iso(stop), "limit": "1000",
                    })
                    assert response.status == 200
                    body = await response.json()
                    assert body["sample"]["window_start"] == iso(start)
                    assert body["sample"]["window_end"] == iso(stop)
                    assert body["sample"]["count"] == 1
                    assert body["status_counts"] == {expected: 1}

    asyncio.run(go())
