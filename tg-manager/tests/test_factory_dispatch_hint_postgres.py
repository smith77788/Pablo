"""The real leader loop and signed Factory API, with no live Telegram client."""
from __future__ import annotations

import asyncio
import contextlib
import os
from time import perf_counter
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
@pytest.mark.parametrize("use_hint,is_group", [(False, False), (True, False), (False, True), (True, True)])
def test_confirmed_private_factory_starts_through_the_real_loop(monkeypatch, use_hint, is_group):
    from bot.utils import subscription
    from services import account_manager, brand_injection, factory_dispatch_hint, mini_app_api
    from services import op_worker as worker, operation_bus
    from services.mini_app_auth import make_token

    owner = 68120001 + int(use_hint) + 2 * int(is_group)
    secret = "1:private-factory-loop-fixture"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setenv("INFRAGRAM_ROLE", "all")
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    for name in ("_enforce_min_plan", "_enforce_immunity"):
        monkeypatch.setattr(operation_bus, name, AsyncMock(return_value=False))
    monkeypatch.setattr(subscription, "require_plan", AsyncMock(return_value=True))
    monkeypatch.setattr(account_manager, "prime_account_transport", AsyncMock())
    monkeypatch.setattr(brand_injection, "is_user_free_tier", AsyncMock(return_value=False))
    monkeypatch.setattr(worker, "circuit_breaker_status", AsyncMock(return_value={}))
    monkeypatch.setattr(worker._infra_mem, "is_account_quarantined", AsyncMock(return_value=False))
    monkeypatch.setattr(worker, "_shutting_down", False)
    # Быстрых дорог к старту две: подсказка фабрики и общий будильник
    # исполнителя на постановку (services/op_submit_wake.py). Каждый прогон
    # оставляет РОВНО одну, иначе зелёный результат не говорит, какая сработала.
    if not use_hint:
        monkeypatch.setattr(factory_dispatch_hint, "offer", lambda *a: None)
    else:
        from services import op_submit_wake
        monkeypatch.setattr(op_submit_wake, "poke", lambda: None)

    def no_client(*a, **k):
        raise AssertionError("No Telegram client may be created")
    monkeypatch.setattr(account_manager, "_make_client", no_client)

    async def run():
        boundary = asyncio.get_running_loop().create_future()
        first_scan = asyncio.Event()
        scan = worker._process_pending

        async def watch_scan(*a, **k):
            await scan(*a, **k)
            first_scan.set()
        monkeypatch.setattr(worker, "_process_pending", watch_scan)

        async def create(session, title, *, about, megagroup, _acc, brand_promo):
            assert session == "fixture" and not brand_promo
            assert title == "F-A"
            assert megagroup is is_group
            assert not boundary.done(), "same confirmed operation reached transport twice"
            lease = await pool.fetchrow(
                "SELECT in_operation,op_lease_owner,op_lease_until>now() FROM tg_accounts WHERE id=$1",
                account,
            )
            assert lease is not None and tuple(lease) == (True, worker._WORKER_ID, True)
            boundary.set_result(perf_counter())
            return {"channel_id": 701000 + owner - 68120001, "title": title, "access_hash": 1,
                    "type": "supergroup" if megagroup else "channel"}
        monkeypatch.setattr(account_manager, "create_channel", create)

        async with asyncpg.create_pool(DSN,min_size=2,max_size=10) as pool:
            await pool.execute("DELETE FROM executor_lease")
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)",owner)
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,added_at,trust_score) "
                "VALUES($1,$2,'fixture',now()-interval '60 days',.9) RETURNING id",
                owner, f"factory-loop:{owner}",
            )
            app = web.Application()
            mini_app_api.setup_routes(app,pool)
            async with TestClient(TestServer(app)) as client:
                # Match production startup: claim and release use this pool.
                # Without it a failed release leaves a process-local quarantine
                # that outlives this fixture and can fence a later monitor test.
                previous_pool = worker._db_pool
                worker.init_op_worker_pool(pool)
                loop_task = asyncio.create_task(worker.run(pool,None))
                try:
                    await asyncio.wait_for(first_scan.wait(),4)
                    payload = {"title":"F-A","is_group":is_group,
                               "channel_count":1,"name_mode":"none","account_ids":[account],"request_id":str(uuid4())}
                    t0 = perf_counter()
                    replies = await asyncio.gather(*(client.post(
                        "/api/miniapp/channels/bulk_create",json=payload,
                        headers={"Authorization":"Bearer "+make_token(owner,secret)}) for _ in range(6)))
                    docs = [await r.json() for r in replies]
                    assert all(r.status==200 for r in replies),docs
                    ids = {int(r["operation_id"]) for r in docs}
                    assert len(ids)==1
                    (op,) = ids
                    delay = await asyncio.wait_for(boundary, worker._POLL_INTERVAL+4) - t0
                    print(f"group={is_group} hint={use_hint} signed submit to synthetic Telegram boundary: {delay:.3f} s")
                    # Раньше без подсказки операция ждала круг поллера
                    # (delay >= _POLL_INTERVAL - 1). Теперь её будит общий
                    # будильник на постановку: тот же обычный разбор очереди
                    # со всеми его проверками, только сразу.
                    assert delay < 2
                    tasks = [t for t in worker._active_op_tasks if t.get_name()==f"op:{op}"]
                    if tasks:
                        await asyncio.wait_for(asyncio.gather(*tasks),5)
                    assert (await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1",op))=="done"
                    assert (await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1",owner))==1
                    released = await pool.fetchrow(
                        "SELECT in_operation,op_lease_owner,op_lease_until FROM tg_accounts WHERE id=$1",
                        account,
                    )
                    assert released is not None and tuple(released) == (False, None, None)
                    assert account not in worker._daily_uncertain_releases
                finally:
                    loop_task.cancel()
                    try:
                        with contextlib.suppress(asyncio.CancelledError):
                            await loop_task
                    finally:
                        worker.init_op_worker_pool(previous_pool)
    asyncio.run(run())


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
def test_fast_claim_never_overrides_queue_order_or_existing_gates(monkeypatch):
    from services import op_worker as worker

    async def run():
        async with asyncpg.create_pool(DSN,min_size=2,max_size=4) as pool:
            await pool.execute("DELETE FROM executor_lease")
            # No real handler. The SQL claim and its status/lease gates are the assertion here.
            called = []
            async def observe(_pool, _bot, row):
                called.append(row["id"])
                worker._active_op_ids.discard(row["id"])
            monkeypatch.setattr(worker, "_run_op_task_guarded", observe)
            monkeypatch.setattr(worker, "_shutting_down", False)
            monkeypatch.setattr(worker, "_MAX_PARALLEL", 1)
            owner=68120100

            async def seed(kind="bulk_create_channels", params="{}", status="pending"):
                return await pool.fetchval(
                    "INSERT INTO operation_queue(owner_id,op_type,total_items,params,status) "
                    "VALUES($1,$2,1,$3::jsonb,$4) RETURNING id",owner,kind,params,status,
                )

            ordinary = await seed("check_accounts_health")
            private = await seed()
            await worker._process_pending(pool,None,factory_hint_ids=[ordinary,private])
            await asyncio.sleep(0)
            assert called==[], "missing executor lease"
            assert await worker._rguard.acquire_executor_lease(pool,worker._WORKER_ID)
            await worker._process_pending(pool,None,factory_hint_ids=[ordinary,private])
            await asyncio.sleep(0)
            assert called==[], "skip neither older work nor accelerate non-factory work"
            await pool.execute("DELETE FROM operation_queue WHERE id=$1",ordinary)
            await pool.execute("UPDATE operation_queue SET pause_requested=true WHERE id=$1",private)
            await worker._process_pending(pool,None,factory_hint_ids=[private])
            await pool.execute("UPDATE operation_queue SET pause_requested=false,requires_approval=true WHERE id=$1",private)
            await worker._process_pending(pool,None,factory_hint_ids=[private])
            await pool.execute("UPDATE operation_queue SET requires_approval=false,scheduled_for=now()+interval '1 hour' WHERE id=$1",private)
            await worker._process_pending(pool,None,factory_hint_ids=[private])
            await pool.execute("UPDATE operation_queue SET scheduled_for=NULL,params='{\"seed_count\":10}' WHERE id=$1",private)
            await worker._process_pending(pool,None,factory_hint_ids=[private])
            await asyncio.sleep(0)
            assert called==[]
            await pool.execute("UPDATE operation_queue SET params='{}' WHERE id=$1",private)
            await pool.execute("INSERT INTO platform_users(user_id,is_banned) VALUES($1,true)",owner)
            await worker._process_pending(pool,None,factory_hint_ids=[private])
            await pool.execute("UPDATE platform_users SET is_banned=false WHERE user_id=$1",owner)
            for _ in range(worker._MAX_PARALLEL_PER_OWNER):
                await seed("check_accounts_health",status="running")
            await worker._process_pending(pool,None,factory_hint_ids=[private])
            await asyncio.sleep(0)
            assert called==[]
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1 AND status='running'",owner)
            await worker._process_pending(pool,None,factory_hint_ids=[private])
            await asyncio.sleep(0)
            assert called==[private]
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1",owner)

    asyncio.run(run())
