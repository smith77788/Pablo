"""Exercise the real queue and private Factory receipts with no Telegram connection."""

import asyncio
import contextlib
import json
import sys
import os
from time import perf_counter
from unittest.mock import AsyncMock
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
_FIXTURE_OWNERS = (68126001, 68126002, 68126003, 68126005, 68126006, 68126009, 68126010)


@pytest.fixture(autouse=True)
def _isolate_fixture_operations():
    # Some scenarios intentionally leave due jobs. The shared test cluster is
    # disposable, but a later worker scenario must never claim those rows.
    assert urlsplit(DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    yield

    async def clean():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("DELETE FROM operation_queue WHERE owner_id=ANY($1::bigint[])",
                               _FIXTURE_OWNERS)
        finally:
            await conn.close()

    asyncio.run(clean())


_RELEASE_WORKER = """
import asyncio, os, sys, asyncpg
from services import op_worker as worker

async def main():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1, max_size=3) as pool:
        worker._db_pool = pool
        ids = [int(item) for item in sys.argv[1:]]
        assert await worker.try_claim_accounts(ids) == ids
        print(worker._WORKER_ID, flush=True)
        while line := await asyncio.to_thread(sys.stdin.readline):
            await worker.release_accounts([int(line)])
            print("released", flush=True)
        await worker.release_accounts(ids)
asyncio.run(main())
"""


_COLD_WORKER = """
import asyncio, os, asyncpg
from unittest.mock import AsyncMock
from services import op_worker as worker, account_manager, brand_injection

def no_client(*a, **k):
    raise AssertionError("No live Telegram client")

async def main():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=2, max_size=10) as pool:
        worker._db_pool = pool
        account_manager._make_client = no_client
        account_manager.prime_account_transport = AsyncMock()
        brand_injection.is_user_free_tier = AsyncMock(return_value=False)
        worker.circuit_breaker_status = AsyncMock(return_value={})
        worker._infra_mem.is_account_quarantined = AsyncMock(return_value=False)
        worker.session_simulator.typing_delay = AsyncMock()
        worker.bounded_flood_sleep = AsyncMock()
        async def create(session, title, *, about, megagroup, _acc, brand_promo):
            assert session == "fixture" and not brand_promo
            seq = await pool.fetchval("INSERT INTO fixture_cold_creates(account_id) VALUES($1) RETURNING id", _acc["id"])
            return {"channel_id": 8120000 + seq, "title": title, "access_hash": 1}
        account_manager.create_channel = create
        scan = worker._process_pending
        first = True
        async def announced(*a, **k):
            nonlocal first
            await scan(*a, **k)
            if first:
                first = False
                print(worker._WORKER_ID, flush=True)
        worker._process_pending = announced
        await worker.run(pool,None)
asyncio.run(main())
"""


@pytest.mark.parametrize("sharded,restart,backlog",
                         [(False,False,False),(True,False,False),(True,True,False),(True,True,True)],
                         ids=["same-process","separate-process","cold-executor","cold-backlog"])
def test_private_lease_handoff_avoids_remaining_backoff(monkeypatch, sharded, restart, backlog):
    from bot.utils.subscription import invalidate_plan_cache
    from services import account_manager, brand_injection, factory_dispatch_hint, mini_app_api
    from services import op_worker as worker, operation_bus
    from services.mini_app_auth import make_token

    owner = 68126009 if backlog else (68126005 if restart else (68126003 if sharded else 68126001))
    secret = "1:private-factory-handoff-fixture"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setenv("INFRAGRAM_ROLE", "all")
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "1" if sharded else "0")
    monkeypatch.setattr(factory_dispatch_hint, "_current", None)
    for name in ("_enforce_min_plan", "_enforce_immunity"):
        monkeypatch.setattr(operation_bus, name, AsyncMock(return_value=False))
    monkeypatch.setattr(account_manager, "prime_account_transport", AsyncMock())
    monkeypatch.setattr(brand_injection, "is_user_free_tier", AsyncMock(return_value=False))
    monkeypatch.setattr(worker, "circuit_breaker_status", AsyncMock(return_value={}))
    monkeypatch.setattr(worker._infra_mem, "is_account_quarantined", AsyncMock(return_value=False))
    monkeypatch.setattr(worker.session_simulator, "typing_delay", AsyncMock())
    monkeypatch.setattr(worker, "bounded_flood_sleep", AsyncMock())
    monkeypatch.setattr(worker, "_shutting_down", False)

    def no_client(*a, **k):
        raise AssertionError("No live Telegram client")
    monkeypatch.setattr(account_manager, "_make_client", no_client)

    async def run():
        first_scan = asyncio.Event()
        boundary = asyncio.Event()
        calls = []
        scan = worker._process_pending

        async def watch_scan(*a, **k):
            await scan(*a, **k)
            first_scan.set()
        monkeypatch.setattr(worker, "_process_pending", watch_scan)

        async def create(session, title, *, about, megagroup, _acc, brand_promo):
            assert session == "fixture" and not brand_promo
            calls.append(_acc["id"])
            boundary.set()
            return {"channel_id": owner * 10 + len(calls), "title": title, "access_hash": 1}
        monkeypatch.setattr(account_manager, "create_channel", create)

        async with asyncpg.create_pool(DSN,min_size=2,max_size=10) as pool:
            monkeypatch.setattr(worker, "_db_pool", pool)
            await pool.execute("DELETE FROM executor_lease")
            if restart:
                await pool.execute("CREATE TABLE IF NOT EXISTS fixture_cold_creates("
                                   "id bigserial, account_id bigint, at timestamptz DEFAULT clock_timestamp())")
                await pool.execute("TRUNCATE fixture_cold_creates")
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)",owner)
            roster = []
            for _ in range(3):
                roster.append(await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str,added_at,trust_score) "
                    "VALUES($1,$2,'fixture',now()-interval '60 days',.9) RETURNING id", owner, str(uuid4()),
                ))
            app = web.Application()
            mini_app_api.setup_routes(app,pool)
            async with TestClient(TestServer(app)) as client:
                auth = {"Authorization": "Bearer " + make_token(owner, secret)}
                payload = {"title": "North", "channel_count": 2, "name_mode": "num",
                           "account_ids": roster, "request_id": str(uuid4())}
                if not sharded:
                    # Six planned channels exceed the real free-plan cap.
                    denied = await client.post("/api/miniapp/channels/bulk_create",
                                               json=payload, headers=auth)
                    assert denied.status == 403, await denied.text()
                    assert "в задании 6" in await denied.text()
                    assert not await pool.fetchval(
                        "SELECT EXISTS(SELECT 1 FROM operation_queue WHERE owner_id=$1)", owner)
                    payload["request_id"] = str(uuid4())
                # The handoff scenarios must enter the queue without relaxing admission.
                await pool.execute(
                    "INSERT INTO subscriptions(user_id, plan, is_active, expires_at) "
                    "VALUES($1,'starter',true, now() + interval '30 days')", owner,
                )
                # Fixture inserts directly; mirror the normal entitlement-cache update.
                invalidate_plan_cache(owner)
                loop_task = asyncio.create_task(worker.run(pool,None))
                holder = cold = None
                try:
                    await asyncio.wait_for(first_scan.wait(),4)
                    if sharded:
                        holder = await asyncio.create_subprocess_exec(
                            sys.executable, "-c", _RELEASE_WORKER, *map(str, roster[1:]),
                            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        )
                        identity = (await asyncio.wait_for(holder.stdout.readline(), 8)).decode().strip()
                        assert holder.pid != os.getpid() and identity != worker._WORKER_ID
                        assert await pool.fetchval(
                            "SELECT op_lease_owner FROM tg_accounts WHERE id=$1", roster[1]) == identity
                    else:
                        assert set(await worker.try_claim_accounts(roster[1:]))==set(roster[1:])

                    async def release(aid):
                        if holder is None:
                            await worker.release_accounts([aid])
                            return
                        holder.stdin.write((str(aid) + "\n").encode())
                        await holder.stdin.drain()
                        assert await asyncio.wait_for(holder.stdout.readline(), 4) == b"released\n"
                    response = await client.post("/api/miniapp/channels/bulk_create",
                                                 json=payload, headers=auth)
                    assert response.status == 200, await response.text()
                    op=int((await response.json())["operation_id"])
                    async def read_wait():
                        for _ in range((worker._POLL_INTERVAL+4)*40):
                            q=await pool.fetchrow(
                                "SELECT status,scheduled_for FROM operation_queue WHERE id=$1",op)
                            if q["status"]=="pending" and q["scheduled_for"]:
                                return q["scheduled_for"]
                            await asyncio.sleep(.025)
                        # Падение без подробностей разбирать нечем: кто взял
                        # операцию (claimed_by — этот процесс или чужой), чем она
                        # кончилась и сколько аккаунтов теста было занято.
                        row = await pool.fetchrow(
                            "SELECT status, claimed_by, result::text AS result, "
                            "       COALESCE(error_msg, last_error) AS err "
                            "  FROM operation_queue WHERE id=$1", op)
                        held = await pool.fetch(
                            "SELECT id, op_lease_owner FROM tg_accounts "
                            " WHERE id = ANY($1::bigint[]) AND op_lease_owner IS NOT NULL",
                            roster)
                        raise AssertionError(
                            "Private batch did not persist its wait: "
                            f"status={row['status']!r} claimed_by={row['claimed_by']!r} "
                            f"(this worker {worker._WORKER_ID!r}) err={row['err']!r} "
                            f"result={(row['result'] or '')[:300]!r} "
                            f"held={[(r['id'], r['op_lease_owner']) for r in held]!r}")
                    deadline=await read_wait()
                    assert not calls
                    if restart:
                        for _ in range(100):
                            stored = await pool.fetchval(
                                "SELECT wake_deadline FROM private_factory_lease_wait WHERE op_id=$1", op)
                            if stored == deadline:
                                break
                            await asyncio.sleep(.025)
                        else:
                            raise AssertionError("Missing durable lease-wait checkpoint")
                        if backlog:
                            from services.factory_dispatch_hint import QUEUE_WAIT_REASON
                            from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY
                            blocker = await pool.fetchval(
                                "INSERT INTO tg_accounts(owner_id,phone,session_str,cooldown_until) "
                                "VALUES($1,$2,'fixture',now()+interval '5 minutes') RETURNING id",
                                owner,str(uuid4()))
                            await pool.execute(
                                """WITH front AS (
                                     INSERT INTO operation_queue(owner_id,op_type,status,params,scheduled_for,last_error)
                                     SELECT $1,'bulk_create_channels','pending',$2::jsonb,$3::timestamptz-interval '8 seconds',$4
                                     FROM generate_series(1,64) RETURNING id,scheduled_for
                                   )
                                   INSERT INTO private_factory_lease_wait
                                   SELECT id,$1,scheduled_for FROM front""",
                                owner,json.dumps({PRIVATE_ROSTER_VERSION_KEY:True,"account_ids":[blocker]}),
                                deadline,QUEUE_WAIT_REASON)
                        loop_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await loop_task
                        # Simulate expiry of the retired test worker's leadership;
                        # the original task deadline and account leases stay intact.
                        await pool.execute("DELETE FROM executor_lease")
                        cold = await asyncio.create_subprocess_exec(
                            sys.executable, "-c", _COLD_WORKER,
                            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL,
                        )
                        ready = (await asyncio.wait_for(cold.stdout.readline(), 12)).decode().strip()
                        assert ready and ready != worker._WORKER_ID and cold.pid != os.getpid()
                    await release(roster[1])
                    assert await pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1",op)==deadline
                    await asyncio.sleep(.4)
                    assert not calls
                    started=perf_counter()
                    old_remaining=await pool.fetchval(
                        "SELECT EXTRACT(EPOCH FROM (scheduled_for-now())) FROM operation_queue WHERE id=$1",op)
                    assert old_remaining > (60 if restart else 80)
                    if restart:
                        assert await pool.fetchval("SELECT count(*) FROM fixture_cold_creates") == 0
                    await release(roster[2])
                    if restart:
                        for _ in range((worker._POLL_INTERVAL+5)*10):
                            if await pool.fetchval(
                                    "SELECT status FROM operation_queue WHERE id=$1",op) == "done":
                                break
                            await asyncio.sleep(.1)
                        else:
                            raise AssertionError("New worker waited on the full fallback deadline")
                        out = await pool.fetch("SELECT account_id FROM fixture_cold_creates ORDER BY id")
                        assert [r["account_id"] for r in out] == roster*2
                        if backlog:
                            assert await pool.fetchval(
                                "SELECT count(*) FROM operation_queue WHERE owner_id=$1 "
                                "AND id<>$2 AND status='pending' AND scheduled_for>now()", owner,op) == 64
                        print(f"cold executor backlog={backlog}: fallback {old_remaining:.2f}s, "
                              f"completion {perf_counter()-started:.3f}s")
                    else:
                        try:
                            await asyncio.wait_for(boundary.wait(), worker._POLL_INTERVAL+4)
                        except TimeoutError:
                            print(f"baseline: no transport, prior backoff still had {old_remaining:.2f} s left")
                            raise
                        gap=perf_counter()-started
                        print(f"lease handoff sharded={sharded}: original remaining {old_remaining:.2f}s, first transport {gap:.3f}s")
                        for _ in range(100):
                            if await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1",op)=="done":
                                break
                            await asyncio.sleep(.025)
                        else:
                            raise AssertionError("Private batch did not complete")
                        assert calls==roster*2
                    assert await pool.fetchval("SELECT count(*) FROM operation_log WHERE op_id=$1 AND status='ok'",op)==6
                finally:
                    if cold and cold.returncode is None:
                        cold.terminate()
                        try:
                            await asyncio.wait_for(cold.wait(), 4)
                        except TimeoutError:
                            cold.kill()
                            await cold.wait()
                    if holder:
                        holder.stdin.close()
                        try:
                            await asyncio.wait_for(holder.wait(), 4)
                        except TimeoutError:
                            holder.kill()
                            await holder.wait()
                    if backlog:
                        # This test shares the disposable database with the
                        # next cold-start fixture. Do not leave its 64 marks.
                        await pool.execute(
                            "DELETE FROM operation_queue WHERE owner_id=$1 AND status='pending'",owner)
                    await worker.release_accounts(roster)
                    loop_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await loop_task
    asyncio.run(run())


def test_lease_event_only_advances_the_exact_available_private_batch():
    from services.factory_dispatch_hint import FactoryWake, QUEUE_WAIT_REASON
    from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY

    async def run():
        owner=68126002
        async with asyncpg.create_pool(DSN,min_size=2,max_size=4) as pool:
            aid=await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                owner, str(uuid4()))
            foreign=await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                owner+1, str(uuid4()))
            deadline=await pool.fetchval("SELECT now()+interval '80 seconds'")
            gate=FactoryWake(pool)
            guards={
                "available":{}, "cancelled":{}, "paused":{}, "approval":{}, "reschedule":{},
                "wrong_owner":{}, "foreign_account":{"account_ids":[foreign]}, "public":{"username_template":"demo"},
                "promotion":{"engage_count":1}, "no_marker":{PRIVATE_ROSTER_VERSION_KEY:False},
                "different_wait":{}, "wrong_type":{}, "locked":{},
            }
            rows={}
            for kind, change in guards.items():
                op=await pool.fetchval(
                    "INSERT INTO operation_queue(owner_id,op_type,status,params,scheduled_for,last_error) "
                    "VALUES($1,$2,$3,$4::jsonb,$5,$6) RETURNING id", owner,
                    "check_accounts_health" if kind=="wrong_type" else "bulk_create_channels",
                    "cancelled" if kind=="cancelled" else "pending",
                    json.dumps({PRIVATE_ROSTER_VERSION_KEY:True,"account_ids":[aid],**change}),
                    deadline, "Другая отсрочка" if kind=="different_wait" else QUEUE_WAIT_REASON)
                rows[kind]=op
                gate.watch(op,owner+int(kind=="wrong_owner"),deadline,{aid})
            await pool.execute("UPDATE operation_queue SET scheduled_for=scheduled_for+interval '1 hour' WHERE id=$1",
                               rows["reschedule"])
            await pool.execute("UPDATE operation_queue SET pause_requested=true WHERE id=$1",rows["paused"])
            await pool.execute("UPDATE operation_queue SET requires_approval=true WHERE id=$1",rows["approval"])

            # Spurious/early release signal cannot change the deadline if a
            # lease or cooldown is still active in the database.
            for clause in ("op_lease_until", "cooldown_until"):
                await pool.execute(f"UPDATE tg_accounts SET {clause}=now()+interval '1 minute' WHERE id=$1",aid)
                await gate.advance_ready_waits()
                assert await pool.fetchval(
                    "SELECT scheduled_for FROM operation_queue WHERE id=$1",rows["available"])==deadline
                await pool.execute(f"UPDATE tg_accounts SET {clause}=NULL WHERE id=$1",aid)
            async with pool.acquire() as locked, locked.transaction():
                await locked.fetchval("SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE",rows["locked"])
                await gate.advance_ready_waits()
            due = await pool.fetch("SELECT id FROM operation_queue WHERE owner_id=$1 AND scheduled_for<=now()",owner)
            assert [r["id"] for r in due]==[rows["available"]]
            assert rows["available"] not in gate.waits and rows["locked"] in gate.waits
            await gate.advance_ready_waits()
            due = await pool.fetch("SELECT id FROM operation_queue WHERE owner_id=$1 AND scheduled_for<=now()",owner)
            assert {r["id"] for r in due}=={rows["available"], rows["locked"]}
            assert rows["locked"] not in gate.waits

    asyncio.run(run())


def test_cold_tickets_do_not_restore_owner_schedules_and_keep_an_indexed_limit():
    from services.factory_dispatch_hint import FactoryWake, QUEUE_WAIT_REASON
    from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY

    async def run():
        owner = 68126006
        async with asyncpg.create_pool(DSN,min_size=2,max_size=5) as pool:
            aid = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                owner,str(uuid4()))
            deadline = await pool.fetchval("SELECT now()+interval '65 seconds'")
            branch = FactoryWake(pool)
            payload = json.dumps({PRIVATE_ROSTER_VERSION_KEY:True,"account_ids":[aid]})

            async def add():
                return await pool.fetchval(
                    "INSERT INTO operation_queue(owner_id,op_type,status,params,scheduled_for,last_error) "
                    "VALUES($1,'bulk_create_channels','pending',$2::jsonb,$3,$4) RETURNING id",
                    owner,payload,deadline,QUEUE_WAIT_REASON)

            available, changed, cancelled, owner_set = [await add() for _ in range(4)]
            for op in (available,changed,cancelled):
                # A previous wait for the same op already expired: the bounded
                # cleanup and its replacement must not modify that row twice.
                await pool.execute(
                    "INSERT INTO private_factory_lease_wait VALUES($1,$2,now()-interval '2 seconds')",
                    op,owner)
                await branch.remember(op,owner,deadline,{aid})
            await pool.execute("UPDATE operation_queue SET scheduled_for=scheduled_for+interval '1 hour' WHERE id=$1",changed)
            await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1",cancelled)
            assert await pool.fetchval(
                "SELECT count(*) FROM private_factory_lease_wait WHERE owner_id=$1 AND wake_deadline=$2",
                owner,deadline) == 3
            cold = FactoryWake(pool)
            await cold.restore_waits()
            assert set(cold.waits) == {available}
            await cold.advance_ready_waits()
            saved = {r["id"]: r for r in await pool.fetch(
                "SELECT id,scheduled_for,status FROM operation_queue WHERE id=ANY($1::integer[])",
                [available,changed,cancelled,owner_set])}
            assert saved[available]["scheduled_for"] < deadline
            assert saved[changed]["scheduled_for"] > deadline
            assert saved[cancelled]["status"] == "cancelled"
            assert saved[owner_set]["scheduled_for"] == deadline

            # The expiry index owns the one boot probe, not a scan of all
            # scheduled jobs. Restore/acquire combo on 32 of 80 marked rows.
            sample_deadline = await pool.fetchval("SELECT now()+interval '25 seconds'")
            await pool.execute(
                """WITH inserted AS (
                     INSERT INTO operation_queue(owner_id,op_type,status,scheduled_for,last_error,params)
                     SELECT $1,'bulk_create_channels','pending',$2,$3,$4::jsonb FROM generate_series(1,80)
                     RETURNING id
                   )
                   INSERT INTO private_factory_lease_wait SELECT id,$1,$2 FROM inserted""",
                owner,sample_deadline,QUEUE_WAIT_REASON,payload)
            await pool.execute(
                """WITH old AS (
                     INSERT INTO operation_queue(owner_id,op_type,status)
                     SELECT $1,'bulk_create_channels','done' FROM generate_series(1,20000)
                     RETURNING id
                   )
                   INSERT INTO private_factory_lease_wait
                     SELECT id,$1,now()-interval '1 hour' FROM old""", owner)
            await pool.execute("ANALYZE private_factory_lease_wait; ANALYZE operation_queue")
            sample = []
            for _ in range(30):
                r = FactoryWake(pool)
                t = perf_counter()
                await r.restore_waits()
                sample.append((perf_counter()-t)*1000)
                assert len(r.waits) == 32
            print(f"cold ticket restore: 32/80 with 20000 expired rows, p95 {sorted(sample)[28]:.2f}ms")
            await cold.restore_waits()
            assert not cold.waits

    asyncio.run(run())


def test_busy_cold_window_rotates_and_two_executors_preserve_owner_deadlines():
    from services.factory_dispatch_hint import FactoryWake, QUEUE_WAIT_REASON
    from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY

    async def run():
        owner = 68126010
        async with asyncpg.create_pool(DSN,min_size=2,max_size=6) as pool:
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)",owner)
            ids = []
            for _ in range(2):
                ids.append(await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'fixture') RETURNING id",
                    owner,str(uuid4())))
            available, busy = ids
            await pool.execute("UPDATE tg_accounts SET op_lease_until=now()+interval '2 minutes' WHERE id=$1",busy)
            deadline = await pool.fetchval("SELECT now()+interval '40 seconds'")
            front = await pool.fetch(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,scheduled_for,last_error)
                   SELECT $1,'bulk_create_channels','pending',$2::jsonb,$3,$4
                   FROM generate_series(1,128) RETURNING id""",
                owner,json.dumps({PRIVATE_ROSTER_VERSION_KEY:True,"account_ids":[busy]}),
                deadline,QUEUE_WAIT_REASON)
            old = FactoryWake(pool)
            await pool.execute(
                "INSERT INTO private_factory_lease_wait SELECT id,$1,$2 FROM UNNEST($3::bigint[]) t(id)",
                owner,deadline,[r["id"] for r in front[:32]])
            for row in front[:32]:
                old.watch(row["id"],owner,deadline,{busy})
            await old.remember(front[32]["id"],owner,deadline,{busy})
            assert len(old.waits)==32
            assert await pool.fetchval("SELECT count(*) FROM private_factory_lease_wait WHERE owner_id=$1",owner)==33
            await pool.execute(
                "INSERT INTO private_factory_lease_wait SELECT id,$1,$2 FROM UNNEST($3::bigint[]) t(id)",
                owner,deadline,[r["id"] for r in front[33:]])

            targets = await pool.fetch(
                """INSERT INTO operation_queue(owner_id,op_type,status,params,scheduled_for,last_error)
                   SELECT $1,'bulk_create_channels','pending',$2::jsonb,$3,$4
                   FROM generate_series(1,4) RETURNING id""",
                owner,json.dumps({PRIVATE_ROSTER_VERSION_KEY:True,"account_ids":[available]}),
                deadline,QUEUE_WAIT_REASON)
            ready, changed, cancelled, foreign = [r["id"] for r in targets]
            await pool.execute("UPDATE operation_queue SET scheduled_for=scheduled_for+interval '1 hour' WHERE id=$1",changed)
            await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1",cancelled)
            await pool.execute(
                "INSERT INTO private_factory_lease_wait SELECT id,CASE WHEN id=$4 THEN $1+1 ELSE $1 END,$2 "
                "FROM UNNEST($3::bigint[]) t(id)",owner,deadline,[ready,changed,cancelled,foreign],foreign)

            a,b=FactoryWake(pool),FactoryWake(pool)
            await asyncio.gather(a.restore_waits(),b.restore_waits())
            await asyncio.gather(a.advance_ready_waits(),b.advance_ready_waits())
            assert await pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1",ready)==deadline
            t=perf_counter()
            await asyncio.gather(a.advance_ready_waits(),b.advance_ready_waits())
            print(f"overflow second probe on two workers: {(perf_counter()-t)*1000:.2f}ms")
            resumed=await pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1",ready)
            assert resumed<deadline
            for _ in range(3):
                await asyncio.gather(a.advance_ready_waits(),b.advance_ready_waits())
            assert await pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1",ready)==resumed
            assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1 AND scheduled_for<=now()",owner)==1
            assert await pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1",changed)>deadline
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1",cancelled)=="cancelled"
            assert await pool.fetchval("SELECT scheduled_for FROM operation_queue WHERE id=$1",foreign)==deadline

    asyncio.run(run())
