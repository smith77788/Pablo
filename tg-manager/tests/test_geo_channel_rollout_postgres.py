"""Large honest Geo creation, using signed HTTP and no Telegram executor."""
from __future__ import annotations

import asyncio
import os
from time import perf_counter
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="требуется PostgreSQL")
OWNER = 8760913
BASE = "/api/miniapp/global_presence"


def test_create_twenty_thousand_then_launch_a_single_wave(monkeypatch):
    from services import mini_app_presence, operation_bus

    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())
    secret = "123456:geo-rollout-fixture"
    monkeypatch.setenv("MANAGER_BOT_TOKEN", secret)
    monkeypatch.setenv("BOT_TOKEN", secret)

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=10) as pool:
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'fixture:rollout','fixture') RETURNING id",
                OWNER)
            ecosystem = await pool.fetchval(
                "INSERT INTO ecosystems(owner_id,name) VALUES($1,'Rollout') RETURNING id", OWNER)
            app = web.Application()
            mini_app_presence.setup_routes(app, pool)

            def auth(who):
                return {"Authorization": "Bearer " + make_token(who, secret)}

            async with TestClient(TestServer(app)) as client:
                async def save(n, **extra):
                    body = {"asset_type": "channel", "custom_cities": "\n".join(
                        f"Town {i}, Ukraine, ua" for i in range(n)
                    ), "per_city": 20, "name_pattern": "Fixture {{CITY_NAME}}",
                        "username_pattern": "local_geo_{{INDEX}}", "username_exact": True,
                        "staged_channels": True, "ecosystem_id": str(ecosystem), "account_ids": [account], **extra}
                    async with client.post(BASE, headers=auth(OWNER), json=body) as r:
                        return r.status, await r.json()

                t0 = perf_counter()
                code, plan = await save(1000)
                if os.getenv("GEO_ROLLOUT_BASELINE") == "1":
                    assert code == 400, plan
                    assert await pool.fetchval("SELECT count(*) FROM global_presence_plans WHERE owner_id=$1", OWNER) == 0
                    print("baseline: rejected 20,000 at the 500-target UI/API cap")
                    return
                assert code == 200, plan
                print(f"20,000 saved over signed HTTP in {(perf_counter()-t0)*1000:.0f} ms")
                assert plan["targets"] == 20000 and len(plan["rollout"]) == 400
                first, second, last = (plan["rollout"][i]["id"] for i in (0, 1, -1))
                stats = await pool.fetchrow(
                    """SELECT count(*) AS targets, count(DISTINCT t.planned_username) AS names,
                              count(DISTINCT t.plan_id) AS plans, count(DISTINCT p.ecosystem_id) AS ecosystems
                       FROM global_presence_targets t JOIN global_presence_plans p ON p.id=t.plan_id
                      WHERE p.owner_id=$1""", OWNER)
                assert tuple(stats.values()) == (20000, 20000, 400, 1)
                assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", OWNER) == 0
                assert (await save(1001))[0] == 400
                assert (await save(26, seed_count=1))[0] == 400
                assert (await save(26, asset_type="bot", username_exact=False))[0] == 400
                assert (await save(26, staged_channels=False))[0] == 400

                async with client.get(BASE, headers=auth(OWNER)) as r:
                    listing = await r.json()
                    assert r.status == 200 and listing["total"] == 1
                    assert listing["plans"][0]["total_targets"] == 20000
                async with client.get(f"{BASE}/{last}", headers=auth(OWNER)) as r:
                    detail = await r.json()
                    assert r.status == 200 and detail["targets_total"] == 50
                    assert detail["rollout"][0]["id"] == first and detail["rollout"][-1]["id"] == last
                async with client.get(f"{BASE}/{last}", headers=auth(OWNER+1)) as r:
                    assert r.status == 404

                async def launch(plan_id):
                    async with client.get(f"{BASE}/{plan_id}", headers=auth(OWNER)) as r:
                        detail = await r.json()
                    review = (detail.get("title_review") or {}).get("revision")
                    body = {"confirmed_destination": str(ecosystem)}
                    if review:
                        body["confirmed_title_review"] = review
                    async with client.post(f"{BASE}/{plan_id}/launch", headers=auth(OWNER),
                                           json=body) as r:
                        return r.status, await r.json()

                a, b = await asyncio.gather(launch(first), launch(second))
                assert sorted((a[0], b[0])) == [200, 409], (a, b)
                chosen, other = (first, second) if a[0] == 200 else (second, first)
                receipt = (await launch(chosen))[1]["operation_id"]
                assert (await launch(chosen))[1]["operation_id"] == receipt
                assert await pool.fetchval("SELECT SUM(total_items) FROM operation_queue WHERE owner_id=$1", OWNER) == 50
                await pool.execute("UPDATE operation_queue SET status='done' WHERE id=$1", int(receipt))
                assert (await launch(other))[0] == 200

                duplicates = await asyncio.gather(*(save(1000) for _ in range(3)))
                assert all(status==200 and data["plan_id"] == first for status, data in duplicates)
                assert await pool.fetchval("SELECT count(*) FROM global_presence_plans WHERE owner_id=$1", OWNER) == 400

                from database import db
                insert = db.create_global_presence_targets
                attempts = 0

                async def fail_second(conn, plan_id, targets):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 2:
                        raise RuntimeError("fixture failure during second wave")
                    return await insert(conn, plan_id, targets)

                monkeypatch.setattr(db, "create_global_presence_targets", fail_second)
                assert (await save(26, name_pattern="Different campaign {{CITY_NAME}}"))[0] == 500
                assert await pool.fetchval("SELECT count(*) FROM global_presence_plans WHERE owner_id=$1", OWNER) == 400

    asyncio.run(scenario())


def test_owned_channel_job_does_not_wait_on_start_notification(monkeypatch):
    from services import account_manager, flood_engine, op_worker, quiet_hours
    from database import db

    monkeypatch.setattr(db, "get_proxy_policy", AsyncMock(return_value="strict"))
    monkeypatch.setattr(db, "get_ipv6_subnet_or_raise", AsyncMock(return_value=None))
    monkeypatch.setattr(account_manager, "prime_account_transport", AsyncMock())
    monkeypatch.setattr(flood_engine, "hydrate_states", AsyncMock())
    monkeypatch.setattr(quiet_hours, "should_hold", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "circuit_breaker_status", AsyncMock(return_value={}))
    monkeypatch.setattr(op_worker, "_shutting_down", False)

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=6) as pool:
            # Only the disposable queue is consumed; stand-in executor has no external calls.
            await pool.execute("DELETE FROM operation_queue WHERE status='pending'")
            op_id = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items)
                   VALUES($1,'global_presence_channel','pending','{"plan_id":44}',50) RETURNING id""", OWNER)
            seen, attempted = [], []

            class SlowSyntheticBot:
                async def send_message(self, *_args, **_kwargs):
                    attempted.append(1)
                    await asyncio.sleep(1.2)

            async def execute(_pool, _bot, picked_id, owner_id, params):
                seen.append((picked_id, owner_id, params["plan_id"], perf_counter()))
                raise asyncio.CancelledError

            monkeypatch.setattr(op_worker, "handler_for", lambda kind: execute)
            previous_notice_id = await pool.fetchval(
                "SELECT COALESCE(max(id), 0) FROM notification_outbox "
                "WHERE user_id=$1 AND pref='op_started'", OWNER,
            )

            def fixture_tasks():
                return [t for t in op_worker._active_op_tasks if t.get_name() == f"op:{op_id}"]

            try:
                t0 = perf_counter()
                await op_worker._process_pending(pool, SlowSyntheticBot())
                tasks = fixture_tasks()
                assert len(tasks) == 1
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
                (picked, owner, plan, at), = seen
                assert (picked, owner, plan) == (op_id, OWNER, 44)
                elapsed = at - t0
                print(f"queue claim to synthetic channel executor: {elapsed*1000:.1f} ms")
                if os.getenv("GEO_NOTIFY_BASELINE") == "1":
                    assert attempted == [1] and elapsed >= 1.2
                else:
                    assert attempted == []
                    # «Принята исполнителем» — только лента мини-аппа (решение
                    # владельца 23.12.2026): в очередь доставки в личку не идёт.
                    assert await pool.fetchval(
                        "SELECT count(*) FROM notification_outbox WHERE user_id=$1 "
                        "AND pref='op_started' AND id>$2", OWNER, previous_notice_id
                    ) == 0
            finally:
                # The outbox worker claims globally. Do not leave this fixture's
                # start notice for an unrelated test after it becomes due.
                pending = fixture_tasks()
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                await pool.execute(
                    "DELETE FROM notification_outbox "
                    "WHERE user_id=$1 AND pref='op_started' AND id>$2",
                    OWNER, previous_notice_id,
                )

    asyncio.run(scenario())


def test_no_second_creation_if_a_staged_wave_lost_the_response(monkeypatch):
    from services import account_manager, op_worker, resource_selector, session_simulator
    from database import db

    calls = []
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker._infra_mem, "is_account_quarantined", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(session_simulator, "typing_delay", AsyncMock())
    monkeypatch.setattr(session_simulator, "chaos_factor", lambda *args: 0.0)

    async def synthetic_create(_session, title, **kwargs):
        calls.append(title)
        if len(calls) == 1:
            # Telegram took the request, but its response never reached the worker.
            raise asyncio.CancelledError
        return {"error": "fixture explicit refusal", "creation_refused": True}

    monkeypatch.setattr(account_manager, "create_channel", synthetic_create)

    async def scenario():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=6) as pool:
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'fixture:staged-lost','fixture') RETURNING id",
                OWNER)
            monkeypatch.setattr(resource_selector, "select_all_active", AsyncMock(return_value=[
                {"id": account, "phone": "fixture", "session_str": "fixture", "trust_score": 0.9}]))
            monkeypatch.setattr(op_worker, "try_claim_accounts", AsyncMock(return_value=[account]))
            plan = await db.create_global_presence_plan(
                pool, OWNER, "channel", "Test", None, {"rollout_key": "fixture"},
                {"account_ids": [account]}, status="pending")
            await db.create_global_presence_targets(pool, plan, [
                {"planned_name": title, "selected_account_id": account} for title in ("A", "B")])
            op_id = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,params,status,total_items)
                   VALUES($1,'global_presence_channel','{}','running',2) RETURNING id""", OWNER)
            with pytest.raises(asyncio.CancelledError):
                await op_worker._exec_global_presence_channel(pool, None, op_id, OWNER, {"plan_id": plan})
            await op_worker._exec_global_presence_channel(pool, None, op_id, OWNER, {"plan_id": plan})
            if os.getenv("GEO_STAGE_BASELINE") == "1":
                assert calls == ["A", "A", "B"]
                print("baseline: called Telegram twice for A after missing confirmation")
                return
            assert calls == ["A", "B"]
            assert await db.reset_failed_targets(pool, plan, OWNER) == 1
            states = await pool.fetch(
                "SELECT status,retryable FROM global_presence_targets WHERE plan_id=$1 ORDER BY id", plan)
            assert [tuple(r.values()) for r in states] == [("failed", False), ("pending", True)]

    asyncio.run(scenario())
