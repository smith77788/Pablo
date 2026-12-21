"""Read the Fleet Doctor's database lease metric without claiming a session."""
from __future__ import annotations

from contextlib import asynccontextmanager
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from services import fleet_doctor

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(urlsplit(DSN).hostname != "127.0.0.1", reason="requires disposable loopback PostgreSQL"),
]


@asynccontextmanager
async def _fixture():
    name = "test_migration_fleet_lease_" + uuid4().hex
    admin = await asyncpg.connect(DSN)
    try:
        await admin.execute(f"CREATE DATABASE {name}")
        conn = await asyncpg.connect(DSN, database=name)
        try:
            await conn.execute("""
                CREATE TABLE tg_accounts (
                    id integer PRIMARY KEY, owner_id bigint NOT NULL, is_active boolean,
                    session_str text, acc_status text, cooldown_until timestamptz,
                    trust_score double precision, in_operation boolean,
                    op_lease_until timestamptz, op_lease_owner text,
                    proxy_id int, cf_relay_url text
                );
                CREATE TABLE operation_queue (
                    id integer PRIMARY KEY, owner_id bigint, status text, op_type text,
                    label text, error_msg text, last_error text, finished_at timestamptz, result jsonb
                );
            """)
            async with conn.transaction():
                yield conn
        finally:
            await conn.close()
    finally:
        try:
            await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        finally:
            await admin.close()


@pytest.mark.parametrize("flag, expiration, expected_busy, expected_stale", [
    (True, "NOW() - interval '1 second'", 0, 1),
    (True, "NULL", 0, 1),
    (False, "NOW() + interval '1 second'", 1, 0),
    (False, "NOW()", 1, 0),
    (True, "NOW() + interval '1 second'", 1, 0),
    (False, "NULL", 0, 0),
])
async def test_fleet_doctor_reports_database_lease_and_not_raw_flag(
    flag, expiration, expected_busy, expected_stale,
):
    async with _fixture() as conn:
        # NOW remains the same in this DB transaction: equality is intentional.
        await conn.execute(f"""
            INSERT INTO tg_accounts VALUES
                (1,111,TRUE,'synthetic','active',NOW()+interval '4 hours',
                 0.84,$1,{expiration},'worker-a',NULL,NULL),
                (2,222,TRUE,'synthetic','active',NULL,
                 0.9,TRUE,NOW()+interval '1 second','worker-b',NULL,NULL)
        """, flag)
        before = await conn.fetch("SELECT * FROM tg_accounts ORDER BY id")
        report = (await fleet_doctor.diagnose(conn, 111))["funnel"]
        assert report["total"] == 1
        assert report["in_operation"] == expected_busy
        assert report.get("stale_operation_flags", 0) == expected_stale
        assert report["not_cooldown"] == 0  # lease metric never makes a paused account eligible
        assert (await conn.fetch("SELECT * FROM tg_accounts ORDER BY id")) == before


async def test_signed_fleet_diagnostics_counts_only_requesting_owners_durable_lease(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_fleet
    from services.mini_app_auth import make_token

    secret = "local-diagnostic-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with _fixture() as conn:
        await conn.execute("""
            INSERT INTO tg_accounts VALUES
                (1,111,TRUE,'synthetic','active',NULL,0.84,TRUE,NULL,NULL,NULL,NULL),
                (2,222,TRUE,'synthetic','active',NULL,0.9,FALSE,NOW(),'worker-b',NULL,NULL)
        """)
        app = web.Application()
        mini_app_fleet.setup_routes(app, conn)
        async with TestClient(TestServer(app)) as client:
            url = "/api/miniapp/fleet/diagnose"
            async with client.get(url) as r:
                assert r.status == 401
            for owner, expected_busy, expected_stale in ((111, 0, 1), (222, 1, 0)):
                async with client.get(url, headers={
                    "Authorization": "Bearer " + make_token(owner, secret)
                }) as r:
                    assert r.status == 200
                    f = (await r.json())["funnel"]
                    assert (f["total"], f["in_operation"]) == (1, expected_busy)
                    assert f.get("stale_operation_flags", 0) == expected_stale


async def test_fleet_doctor_direct_transport_is_a_single_owner_scoped_count():
    async with _fixture() as conn:
        await conn.execute("""
            INSERT INTO tg_accounts (id,owner_id,is_active,proxy_id,cf_relay_url) VALUES
                (1,111,TRUE,51,'https://relay.fixture.invalid'),
                (2,111,TRUE,NULL,NULL),
                (3,111,TRUE,NULL,''),
                (4,111,TRUE,52,NULL),
                (5,111,TRUE,NULL,'https://relay.fixture.invalid'),
                (6,111,FALSE,NULL,NULL),
                (7,222,TRUE,NULL,NULL)
        """)
        report = (await fleet_doctor.diagnose(conn, 111))["transport"]
        assert {k: report[k] for k in ("total", "with_proxy", "with_relay", "no_proxy", "direct_only")} == {
            "total": 5, "with_proxy": 2, "with_relay": 2, "no_proxy": 3, "direct_only": 2
        }
        empty = (await fleet_doctor.diagnose(conn, 333))["transport"]
        assert empty["direct_only"] == empty["total"] == 0


async def test_fleet_doctor_does_not_report_zero_when_transport_read_fails():
    class UnreadableTransport:
        async def fetchrow(self, *args):
            raise RuntimeError("synthetic database failure")

        async def fetchval(self, *args):
            raise RuntimeError("synthetic database failure")

    result = await fleet_doctor._transport_summary(UnreadableTransport(), 111)
    assert all(result[key] is None for key in
               ("total", "with_proxy", "with_relay", "no_proxy", "direct_only"))


async def test_signed_fleet_diagnostics_distinguishes_local_errors_and_connection_evidence(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_fleet
    from services.mini_app_auth import make_token

    secret = "local-fleet-error-classes-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with _fixture() as conn:
        await conn.execute("""
            INSERT INTO tg_accounts VALUES
                (1,111,TRUE,'synthetic','active',NULL,0.84,FALSE,NULL,NULL,NULL,NULL),
                (2,222,TRUE,'synthetic','active',NULL,0.90,FALSE,NULL,NULL,NULL,NULL);
            INSERT INTO operation_queue (id,owner_id,status,op_type,error_msg,finished_at) VALUES
                (21,111,'failed','fixture','Local database timeout',NOW()),
                (22,111,'failed','fixture','Report row duplicated',NOW()),
                (23,222,'failed','fixture','Ошибка подключения к Telegram: timed out',NOW());
        """)
        operations_before = await conn.fetch("SELECT * FROM operation_queue ORDER BY id")
        app = web.Application()
        mini_app_fleet.setup_routes(app, conn)
        async with TestClient(TestServer(app)) as client:
            url = "/api/miniapp/fleet/diagnose"
            for owner, expected, past_ids in ((111, "ok", {21,22}), (222, "transport_fail", {23})):
                async with client.get(url, headers={
                    "Authorization": "Bearer " + make_token(owner, secret)
                }) as response:
                    assert response.status == 200
                    report = await response.json()
                assert {row["id"] for row in report["recent_errors"]} == past_ids
                assert report["funnel"]["not_cooldown"] == 1
                assert report["verdict"]["key"] == expected
            assert await conn.fetch("SELECT * FROM operation_queue ORDER BY id") == operations_before


async def test_signed_fleet_trust_catalogue_distinguishes_unknown_and_measured(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_fleet
    from services.mini_app_auth import make_token

    secret = "local-fleet-trust-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with _fixture() as conn:
        await conn.execute("""
            ALTER TABLE tg_accounts ADD COLUMN phone text, ADD COLUMN first_name text,
                                    ADD COLUMN username text;
            INSERT INTO tg_accounts
              (id,owner_id,is_active,session_str,acc_status,cooldown_until,trust_score,first_name)
              VALUES (1,111,TRUE,'synthetic','active',NULL,NULL,'Unknown fixture'),
                     (2,111,TRUE,'synthetic','active',NULL,0.1,'Measured fixture'),
                     (3,111,TRUE,'synthetic','active',NOW()+interval '1 hour',NULL,'Paused fixture'),
                     (4,222,TRUE,'synthetic','active',NULL,0.9,'Foreign fixture');
        """)
        before = await conn.fetch("SELECT * FROM tg_accounts ORDER BY id")
        app = web.Application()
        mini_app_fleet.setup_routes(app, conn)
        async with TestClient(TestServer(app)) as client:
            root = "/api/miniapp/fleet/diagnose"
            headers = {"Authorization": "Bearer " + make_token(111, secret)}
            for path in (root, root + "/blocked?step=operable_join"):
                async with client.get(path) as response:
                    assert response.status == 401
            async with client.get(root, headers=headers) as response:
                assert response.status == 200
                report = await response.json()
            assert report["verdict"]["key"] == "trust_unknown"
            f = report["funnel"]
            assert (f["not_cooldown"], f["trust_unknown"], f["operable_join"], f["operable_invite"]) == (2,1,0,0)
            for step in ("operable_join", "operable_invite"):
                async with client.get(root + "/blocked?step=" + step, headers=headers) as response:
                    assert response.status == 200
                    listed = await response.json()
                assert listed["total"] == 2
                assert [(i["id"], i["reason"]) for i in listed["items"]][0] == (1, "оценка доверия отсутствует")
                assert [i["id"] for i in listed["items"]] == [1,2]
                assert "0.10" in listed["items"][1]["reason"]
        assert await conn.fetch("SELECT * FROM tg_accounts ORDER BY id") == before
