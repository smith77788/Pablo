"""Signed private Factory launch, durable queue and real PG account leases."""
from __future__ import annotations

import asyncio
import os
from time import monotonic, perf_counter, time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")


SCENARIOS = (
    "busy_release", "retry_reordered", "retired", "dies_midrun",
    "cooldown_release", "owner_stopped", "large_busy",
)


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_confirmed_private_factory_preserves_every_target(monkeypatch, scenario):
    from services import account_manager, brand_injection, mini_app_api, operation_bus
    from services import op_worker as w
    from services.mini_app_auth import make_token

    secret = "1:confirmed-roster-fixture"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock(return_value=False))
    monkeypatch.setattr(brand_injection, "is_user_free_tier", AsyncMock(return_value=False))
    monkeypatch.setattr(account_manager, "prime_account_transport", AsyncMock())
    monkeypatch.setattr(w.session_simulator, "typing_delay", AsyncMock())
    monkeypatch.setattr(w.session_simulator, "chaos_factor", lambda: 1.0)
    pacing = AsyncMock()
    monkeypatch.setattr(w, "bounded_flood_sleep", pacing)
    monkeypatch.setattr(w, "_shutting_down", False)
    monkeypatch.setattr(w, "circuit_breaker_status", AsyncMock(return_value={}))
    monkeypatch.setattr(w._infra_mem, "is_account_quarantined", AsyncMock(return_value=False))

    def no_client(*a, **k):
        raise AssertionError("Live Telegram is never part of this test")

    monkeypatch.setattr(account_manager, "_make_client", no_client)
    owner = 68120800 + SCENARIOS.index(scenario)
    clock = [0.0]
    if scenario == "cooldown_release":
        from services import flood_engine

        # Advance only the flood engine's fixture clock, not asyncio or
        # the worker's clocks. The account pause is enforced until expiry.
        monkeypatch.setattr(flood_engine, "time", SimpleNamespace(
            monotonic=lambda: monotonic() + clock[0], time=time))
        monkeypatch.setattr(flood_engine, "_flood_state", {})

    async def run():
        calls = []

        async def create(session, title, *, about, megagroup, _acc, brand_promo):
            assert not brand_promo and _acc["owner_id"] == owner
            calls.append((_acc["id"], title))
            if scenario == "dies_midrun" and len(calls) == 1:
                return {"error": "session revoked", "banned": True}
            return {"channel_id": owner * 10 + len(calls) + 2, "access_hash": 1}

        monkeypatch.setattr(account_manager, "create_channel", create)
        async with asyncpg.create_pool(DSN, min_size=2, max_size=8) as pool:
            monkeypatch.setattr(w, "_db_pool", pool)
            await pool.execute("DELETE FROM executor_lease")
            assert await w._rguard.acquire_executor_lease(pool, w._WORKER_ID)
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1),($1+1+100)", owner)

            async def make_account(uid, trust):
                return await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str,trust_score) "
                    "VALUES($1,$2,'fixture',$3) RETURNING id", uid, str(uuid4()), trust,
                )

            a, b = await make_account(owner, .45), await make_account(owner, .95)
            foreign = await make_account(owner + 101, .99)
            roster = [a, b]
            if scenario == "large_busy":
                roster += [await make_account(owner, .8) for _ in range(23)]
            per_account = 6 if scenario == "owner_stopped" else 2
            target_count = len(roster) * per_account
            payload = {"title": "North", "is_group": scenario != "busy_release",
                       "name_mode": "num", "channel_count": per_account, "account_ids": roster,
                       "request_id": str(uuid4())}
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                auth = {"Authorization": "Bearer " + make_token(owner, secret)}
                denied = await client.post("/api/miniapp/channels/bulk_create", headers=auth, json={
                    **payload, "account_ids": [a, foreign]})
                assert denied.status == 409
                replies = await asyncio.gather(*(client.post(
                    "/api/miniapp/channels/bulk_create", headers=auth, json=payload) for _ in range(4)))
                docs = [await r.json() for r in replies]
                assert all(r.status == 200 for r in replies), docs
                assert len({str(doc["operation_id"]) for doc in docs}) == 1
                op = int(docs[0]["operation_id"])
                assert all(doc["count"] == target_count for doc in docs)
                same = await client.post("/api/miniapp/channels/bulk_create", headers=auth, json={
                    **payload, "request_id": str(uuid4())})
                assert str((await same.json())["operation_id"]) == str(op)

            async def dispatch(*, fast=False):
                await w._process_pending(pool, None, factory_hint_ids=[op] if fast else None)
                tasks = [t for t in w._active_op_tasks if t.get_name() == f"op:{op}"]
                if tasks:
                    await asyncio.wait_for(asyncio.gather(*tasks), 5)
                return await pool.fetchrow(
                    "SELECT status,total_items,done_items,scheduled_for,last_error FROM operation_queue WHERE id=$1", op,
                )

            if scenario in ("busy_release", "large_busy"):
                await pool.execute(
                    "UPDATE tg_accounts SET op_lease_owner='other-replica',in_operation=true,"
                    "op_lease_until=now()+interval '10 minutes' WHERE id=$1", b,
                )
                before = perf_counter()
                waiting = await dispatch(fast=True)
                print(f"held account: status={waiting['status']}, total={waiting['total_items']}, "
                      f"Telegram calls={len(calls)}, elapsed_ms={(perf_counter()-before)*1000:.2f}")
                assert waiting["status"] == "pending" and waiting["total_items"] == target_count and not calls
                assert waiting["scheduled_for"] and "занят" in waiting["last_error"]
                assert await pool.fetchval("SELECT op_lease_owner FROM tg_accounts WHERE id=$1", a) is None
                assert await pool.fetchval("SELECT op_lease_owner FROM tg_accounts WHERE id=$1", b) == "other-replica"
                assert (await dispatch())["status"] == "pending"
                await pool.execute(
                    "UPDATE tg_accounts SET op_lease_owner=NULL,op_lease_until=NULL,in_operation=false WHERE id=$1", b)
                await pool.execute("UPDATE operation_queue SET scheduled_for=now()-interval '1 sec' WHERE id=$1", op)
            elif scenario == "cooldown_release":
                until = await pool.fetchval(
                    "UPDATE tg_accounts SET cooldown_until=now()+interval '10 minutes' "
                    "WHERE id=$1 RETURNING cooldown_until", b)
                waiting = await dispatch()
                assert waiting["status"] == "pending" and waiting["total_items"] == target_count and not calls
                assert 0 <= (waiting["scheduled_for"] - until).total_seconds() < 2
                assert "пауза" in waiting["last_error"]
                assert flood_engine.is_account_cooling(b)
                assert (await dispatch())["status"] == "pending" and not calls
                clock[0] += 601
                assert not flood_engine.is_account_cooling(b)
                await pool.execute(
                    "UPDATE tg_accounts SET cooldown_until=now()-interval '1 sec' WHERE id=$1", b)
                await pool.execute("UPDATE operation_queue SET scheduled_for=now()-interval '1 sec' WHERE id=$1", op)
            elif scenario == "owner_stopped":
                assert (await operation_bus.stop_accounts(pool, op, owner, [b]))["ok"]
            elif scenario == "retry_reordered":
                # A previous attempt saved one durable receipt, then scores changed.
                await pool.execute(
                    "INSERT INTO operation_log(op_id,step_num,target,status,message) "
                    "VALUES($1,1,'North 1','ok','channel_id=123456')", op)
                await pool.execute(
                    "UPDATE tg_accounts SET trust_score=CASE WHEN id=$1 THEN .72 ELSE .81 END "
                    "WHERE id=ANY($2::int[])", a, [a, b])
            elif scenario == "retired":
                await pool.execute("UPDATE tg_accounts SET is_active=false WHERE id=$1", b)

            before = perf_counter()
            final = await dispatch()
            expected = [(aid, f"North {i}") for i, aid in enumerate(roster * per_account, 1)]
            print(f"{scenario}: {len(calls)} Telegram calls in {(perf_counter()-before)*1000:.2f} ms")
            if scenario == "retry_reordered":
                expected = expected[1:]
            if scenario == "dies_midrun":
                expected = [expected[i] for i in (0, 1, 3)]
            if scenario == "owner_stopped":
                expected = expected[::2]
            if scenario == "retired":
                expected = []
            assert calls == expected
            assert final["total_items"] == target_count
            wanted = {"retired": "failed", "dies_midrun": "partial", "owner_stopped": "partial"}
            assert final["status"] == wanted.get(scenario, "done")
            if expected:
                assert final["done_items"] == target_count
            assert await pool.fetchval(
                "SELECT count(*) FROM operation_queue WHERE owner_id=$1", owner) == 1
            assert await pool.fetchval(
                "SELECT count(*) FROM operation_log WHERE op_id=$1 AND status='ok'", op
            ) == {"retired": 0, "dies_midrun": 2, "owner_stopped": per_account}.get(scenario, target_count)
            if scenario == "owner_stopped":
                gaps = [c.args[0] for c in pacing.await_args_list]
                assert all(45 <= gap <= 90 for gap in gaps[:4])
                assert 120 <= gaps[4] <= 300  # cooling after the fifth actual call
            if scenario in ("busy_release", "large_busy"):
                assert pacing.await_count == target_count - 1
                proofs = await pool.fetch(
                    "SELECT step_num,message FROM operation_log "
                    "WHERE op_id=$1 AND status='ok' ORDER BY step_num", op)
                assert [r["step_num"] for r in proofs] == list(range(1, target_count + 1))
                assert len({r["message"] for r in proofs}) == target_count

    asyncio.run(run())
