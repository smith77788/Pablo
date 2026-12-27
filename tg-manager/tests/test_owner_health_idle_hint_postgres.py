"""Only the normal FIFO head can be accelerated by an owner health hint.

Uses the actual dispatcher SQL against disposable PostgreSQL, with the operation
handler replaced so no Telegram session or other external action is possible.
"""

from __future__ import annotations

import asyncio
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
_QUICK = '{"account_ids":[12],"check_spambot":false}'


# ПОЧЕМУ ЧУЖИЕ ОЖИДАЮЩИЕ ОТКЛАДЫВАЮТСЯ. Обычный опрос берёт самые старые
# ожидающие операции ВСЕЙ базы, не только этого теста, и подсказка здоровья
# двигает только голову ВСЕЙ очереди. Тесты одной части CI делят одну базу, и
# более ранний тест иногда оставляет свои ожидающие строки (27.12.2026 их было
# две). Они старше строк этого теста, поэтому занимали два слота из четырёх, и
# test_health_hint_waits_for_strict_fifo_but_normal_claim_still_batches падал
# через раз с {older, first} вместо {older, first, later} (три вливания из семи).
# На время теста такие строки помечаются requires_approval — отбор их не видит,
# статус и всё остальное не меняется, — а в finally пометка возвращается.
async def _set_aside_foreign_pending(pool, owners):
    return await pool.fetch(
        """WITH foreign_rows AS (
               SELECT id, requires_approval AS was
               FROM operation_queue
               WHERE status='pending' AND requires_approval IS NOT TRUE
                 AND owner_id <> ALL($1::bigint[])
               FOR UPDATE
           )
           UPDATE operation_queue oq SET requires_approval=TRUE
           FROM foreign_rows f WHERE oq.id=f.id
           RETURNING oq.id, f.was""",
        list(owners),
    )


async def _restore_foreign_pending(pool, parked):
    if not parked:
        return
    await pool.execute(
        "UPDATE operation_queue oq SET requires_approval=v.was "
        "FROM unnest($1::bigint[], $2::boolean[]) AS v(id, was) WHERE oq.id=v.id",
        [r["id"] for r in parked],
        [r["was"] for r in parked],
    )


async def _exercise(monkeypatch, scenario):
    from services import op_worker as worker
    from services import shared_sessions

    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}

    async def no_refresh(_pool):
        return None

    monkeypatch.setattr(shared_sessions, "refresh_from_db", no_refresh)
    monkeypatch.setattr(worker, "_shutting_down", False)
    monkeypatch.setattr(worker, "_MAX_PARALLEL", 4)
    monkeypatch.setattr(worker, "_MAX_PARALLEL_PER_OWNER", 2)
    monkeypatch.setattr(worker, "_active_op_ids", set())
    monkeypatch.setattr(worker, "_active_op_tasks", set())
    monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
    monkeypatch.setattr(worker, "_op_started_mono", {})
    # Фоновые циклы прошлых тестов держат аренду/свой pool: без сброса
    # acquire_executor_lease отвечает False, а claim видит «pool is closing».
    from services import replica_guard as _rguard
    monkeypatch.setattr(_rguard, "_lease_held_by", None)
    monkeypatch.setattr(_rguard, "_local_lease_windows", {})
    called = []
    owner = 68121300

    async def observe(_pool, _bot, row):
        # Чужие операции сюда приходить не должны: их откладывает
        # _set_aside_foreign_pending ниже. Фильтр — вторая линия защиты.
        if row.get("owner_id") in (owner, owner + 1):
            called.append(row["id"])
        worker._active_op_ids.discard(row["id"])

    monkeypatch.setattr(worker, "_run_op_task_guarded", observe)

    async with asyncpg.create_pool(DSN, min_size=2, max_size=4) as pool:
        await pool.execute("DELETE FROM executor_lease")
        parked = await _set_aside_foreign_pending(pool, (owner, owner + 1))
        try:

            async def seed(
                kind="check_accounts_health", params=_QUICK, uid=owner, status="pending"
            ):
                return await pool.fetchval(
                    "INSERT INTO operation_queue(owner_id, op_type, total_items, params, status) "
                    "VALUES($1,$2,1,$3::jsonb,$4) RETURNING id",
                    uid,
                    kind,
                    params,
                    status,
                )

            async def claim(**kwargs):
                await worker._process_pending(pool, None, **kwargs)
                await asyncio.sleep(0)

            async def leased():
                assert await worker._rguard.acquire_executor_lease(
                    pool, worker._WORKER_ID
                )

            await scenario(pool, seed, claim, leased, called, worker, owner)
        finally:
            await _restore_foreign_pending(pool, parked)
            await pool.execute(
                "DELETE FROM operation_queue WHERE owner_id IN ($1,$2)",
                owner,
                owner + 1,
            )
            await pool.execute("DELETE FROM platform_users WHERE user_id=$1", owner)
            await pool.execute(
                "DELETE FROM executor_lease WHERE worker_id=$1", worker._WORKER_ID
            )


async def _strict_fifo_then_batch(pool, seed, claim, leased, called, _worker, owner):
    # Even with four slots, the hint cannot pass older ordinary work.
    older = await seed("bulk_create_channels", uid=owner + 1)
    first = await seed()
    later = await seed(
        params='{"account_ids":[12],"check_spambot":false,"cross_owner":false}'
    )
    await claim(health_hint_ids=(first, later))
    assert called == [], "no executor lease"
    await leased()
    await claim(health_hint_ids=())
    assert called == [], "an empty hint is not a standard poll"
    await claim(health_hint_ids=(older, first, later))
    assert called == [], "an unrelated type or a newer row cannot start"
    async with pool.acquire() as conn, conn.transaction():
        await conn.fetchval(
            "SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", older
        )
        await claim(health_hint_ids=(first, later))
        assert called == [], "an older locked row is not permission to reorder"
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM operation_queue WHERE id=ANY($1::bigint[]) AND status='pending'",
            [older, first, later],
        )
        == 3
    )
    await claim()
    assert set(called) == {older, first, later}
    assert len(called) == 3, "a lost hint still uses the standard batch poll"


def test_health_hint_waits_for_strict_fifo_but_normal_claim_still_batches(monkeypatch):
    asyncio.run(_exercise(monkeypatch, _strict_fifo_then_batch))


def test_rows_left_by_earlier_tests_do_not_take_this_tests_slots(monkeypatch):
    """Регресс к флаку 27.12.2026: две более старые чужие ожидающие строки
    (как их оставляет ранний тест той же части CI) занимали два слота из
    четырёх, и обычный опрос запускал {older, first} без later. Теперь они
    отложены на время теста и после него возвращаются как были."""
    stranger = 68121302

    async def leave_two_foreign_rows():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute(
                "DELETE FROM operation_queue WHERE owner_id=$1", stranger
            )
            return [
                await conn.fetchval(
                    "INSERT INTO operation_queue(owner_id, op_type, total_items, params, status, requires_approval) "
                    "VALUES($1,'bulk_create_channels',1,'{}'::jsonb,'pending',$2) RETURNING id",
                    stranger,
                    was,
                )
                for was in (False, None)
            ]
        finally:
            await conn.close()

    async def foreign_state(ids):
        conn = await asyncpg.connect(DSN)
        try:
            return [
                tuple(r)
                for r in await conn.fetch(
                    "SELECT status, requires_approval FROM operation_queue "
                    "WHERE id=ANY($1::bigint[]) ORDER BY id",
                    ids,
                )
            ]
        finally:
            await conn.execute(
                "DELETE FROM operation_queue WHERE owner_id=$1", stranger
            )
            await conn.close()

    foreign = asyncio.run(leave_two_foreign_rows())
    try:
        asyncio.run(_exercise(monkeypatch, _strict_fifo_then_batch))
    finally:
        state = asyncio.run(foreign_state(foreign))
    assert state == [("pending", False), ("pending", None)], (
        "чужие строки возвращены как были и не запущены"
    )


def test_health_hint_only_claims_exact_matching_head_once(monkeypatch):
    async def scenario(pool, seed, claim, leased, called, _worker, owner):
        first = await seed(
            params='{"account_ids":[12],"check_spambot":false,"cross_owner":false}'
        )
        later = await seed(uid=owner + 1)
        await leased()
        await claim(health_hint_ids=(first,), factory_hint_ids=[first])
        assert called == [], "two hint modes may not share one claim"
        await claim(health_hint_ids=(later,))
        assert called == [], "a correct type does not waive exact FIFO"
        await claim(health_hint_ids=(first, first, later))
        assert called == [first], "only one healthy queue head may be advanced"
        assert (
            await pool.fetchval(
                "SELECT status FROM operation_queue WHERE id=$1",
                later,
            )
            == "pending"
        )
        await claim(health_hint_ids=(first, first))
        assert called == [first], "duplicate or obsolete hint must not launch again"
        await claim(health_hint_ids=(later,))
        assert called == [first, later]

    asyncio.run(_exercise(monkeypatch, scenario))


def test_health_hint_keeps_durable_normal_gates_and_rejects_admin_shape(monkeypatch):
    async def scenario(pool, seed, claim, leased, called, worker, owner):
        first = await seed()
        await leased()
        for field, value, reset in (
            ("pause_requested", "true", "false"),
            ("requires_approval", "true", "false"),
            ("scheduled_for", "now()+interval '1 hour'", "NULL"),
            ("scheduled_for", "now()-interval '1 hour'", "NULL"),
            ("started_at", "now()-interval '1 hour'", "NULL"),
            ("retry_count", "1", "0"),
            ("total_items", "2", "1"),
        ):
            await pool.execute(
                f"UPDATE operation_queue SET {field}={value} WHERE id=$1", first
            )
            await claim(health_hint_ids=(first,))
            assert called == [], field
            assert (
                await pool.fetchval(
                    "SELECT status FROM operation_queue WHERE id=$1",
                    first,
                )
                == "pending"
            ), "the hint must not run normal-poll maintenance"
            await pool.execute(
                f"UPDATE operation_queue SET {field}={reset} WHERE id=$1", first
            )
        await pool.execute(
            "INSERT INTO platform_users(user_id,is_banned) VALUES($1,true)", owner
        )
        await claim(health_hint_ids=(first,))
        await pool.execute(
            "UPDATE platform_users SET is_banned=false WHERE user_id=$1", owner
        )
        for params in (
            '{"account_ids":[12],"check_spambot":false,"cross_owner":true}',
            '{"account_ids":[12],"check_spambot":false,"cross_owner":"false"}',
            '{"account_ids":[12],"check_spambot":false,"cross_owner":null}',
            '{"account_ids":[12],"check_spambot":false,"custom_indication":true}',
            '{"account_ids":[12],"check_spambot":"false"}',
            '{"account_ids":[12],"check_spambot":true}',
            '{"account_ids":[12]}',
            '{"account_ids":[],"check_spambot":false}',
            '{"account_ids":{},"check_spambot":false}',
            '{"account_ids":["12"],"check_spambot":false}',
            '{"account_ids":[-1],"check_spambot":false}',
            '{"account_ids":[0],"check_spambot":false}',
            '{"account_ids":[12.1],"check_spambot":false}',
            '{"account_ids":[9223372036854775808],"check_spambot":false}',
            "[]",
            "null",
            '"malformed scalar"',
        ):
            await pool.execute(
                "UPDATE operation_queue SET params=$2::jsonb WHERE id=$1", first, params
            )
            await claim(health_hint_ids=(first,))
            assert called == [], params
        await pool.execute(
            "UPDATE operation_queue SET params=$2::jsonb WHERE id=$1", first, _QUICK
        )
        for _ in range(worker._MAX_PARALLEL_PER_OWNER):
            await seed(status="running")
        await claim(health_hint_ids=(first,))
        await pool.execute(
            "DELETE FROM operation_queue WHERE owner_id=$1 AND status='running'", owner
        )
        worker._active_op_ids.update(range(-worker._MAX_PARALLEL, 0))
        await claim(health_hint_ids=(first,))
        worker._active_op_ids.clear()
        async with pool.acquire() as conn, conn.transaction():
            await conn.fetchval(
                "SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", first
            )
            await claim(health_hint_ids=(first,))
        assert called == [], "cannot skip active capacity, owner capacity, or row lock"
        await claim(health_hint_ids=(first,))
        assert called == [first]

    asyncio.run(_exercise(monkeypatch, scenario))


@pytest.mark.parametrize(
    "use_hint, handoff", [(False, False), (True, False), (True, True)],
    ids=["periodic-fallback", "idle-hint", "confirmed-background-handoff"],
)
def test_quick_owner_health_submit_to_durable_receipt(monkeypatch, use_hint, handoff):
    import json
    from contextlib import contextmanager, suppress
    from time import perf_counter

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from database import db
    from services import (
        account_health,
        account_manager,
        mini_app_api,
        operation_bus,
        owner_health_hint,
    )
    from services import op_worker as worker
    from services.mini_app_auth import make_token

    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    secret = "1:private-owner-health-http-fixture"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setenv("INFRAGRAM_ROLE", "all")
    # Быстрых дорог к старту две: подсказка здоровья и общий будильник
    # исполнителя на постановку (services/op_submit_wake.py). Прогон с
    # подсказкой выключает будильник, прогон без неё — подсказку: иначе
    # зелёный результат не говорит, какая из дорог сработала.
    if not use_hint:
        monkeypatch.setattr(owner_health_hint, "offer", lambda *_args, **_kwargs: None)
    else:
        from services import op_submit_wake
        monkeypatch.setattr(op_submit_wake, "poke", lambda: None)
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(worker, "_shutting_down", False)
    monkeypatch.setattr(worker, "_active_op_ids", set())
    monkeypatch.setattr(worker, "_active_op_tasks", set())
    monkeypatch.setattr(worker, "_op_started_mono", {})
    monkeypatch.setattr(account_health, "_health_cache", {})
    monkeypatch.setattr(account_manager, "_OWNER_PROXY_POLICY", {})
    monkeypatch.setattr(account_manager, "_OWNER_IPV6_SUBNET", {})
    monkeypatch.setattr(account_manager, "_ACC_TRANSPORT", {})
    # Как в _exercise: фоновые циклы прошлых тестов той же части CI держат
    # окно аренды replica_guard, и без сброса acquire_executor_lease отвечает
    # False («очередь разбирает другой процесс»), а исполнитель так и не
    # доходит до ожидания подсказки.
    from services import replica_guard as _rguard
    monkeypatch.setattr(_rguard, "_lease_held_by", None)
    monkeypatch.setattr(_rguard, "_local_lease_windows", {})
    probes = []

    async def noop(*_args, **_kwargs):
        return None

    def forbidden(*_args, **_kwargs):
        pytest.fail("No Telegram client may be created by this test")

    async def probe(_session, *, _acc, check_spambot):
        assert check_spambot is False
        probes.append(_acc["id"])
        return {
            "status": "active",
            "reason": "fixture known verdict",
            "restriction_checked": not handoff,
        }

    monkeypatch.setattr(worker, "_notify_operation_accepted", noop)
    monkeypatch.setattr(db, "notify_if_enabled", noop)
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", noop)
    monkeypatch.setattr(operation_bus, "_enforce_immunity", noop)
    monkeypatch.setattr(account_manager, "check_account_status_full", probe)
    monkeypatch.setattr(account_manager, "_make_client", forbidden)

    async def run():
        monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
        waiting = asyncio.Event()
        listen = owner_health_hint.listen

        @contextmanager
        def observe_idle(pool):
            with listen(pool) as wake:
                waiting.set()
                yield wake

        monkeypatch.setattr(owner_health_hint, "listen", observe_idle)
        owner = 68121311 + use_hint + handoff
        async with asyncpg.create_pool(DSN, min_size=2, max_size=8) as pool:
            await pool.execute(
                "ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT"
            )
            await pool.execute("DELETE FROM executor_lease")
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)", owner)
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status) "
                "VALUES($1,$2,'synthetic-session',TRUE,$3) RETURNING id",
                owner,
                f"synthetic-health-idle:{owner}",
                "active" if handoff else "fixture_old_verdict",
            )
            free_account = None
            if handoff:
                # With all rows leased, regular dispatch can park at its
                # preflight. A second, already-free owned row lets the actual
                # handler run and exercise its partial local handoff path.
                free_account = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status) "
                    "VALUES($1,$2,'synthetic-session',TRUE,'active') RETURNING id",
                    owner, f"synthetic-health-idle-free:{owner}",
                )
            expected = [account, free_account] if handoff else [account]
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            worker.init_op_worker_pool(pool)
            release_gate, release_entered, demand, selected, resume_claim = (
                asyncio.Event() for _ in range(5)
            )
            releasing = None
            initial_attempt = None
            if handoff:
                real_demand = worker._note_op_demand
                claim_available = worker._claim_available_accounts

                async def observe_claim(op_id, rows, owner_id):
                    if owner_id == owner and account in {r["id"] for r in rows}:
                        selected.set()
                        await resume_claim.wait()
                    return await claim_available(op_id, rows, owner_id)

                def note_demand(ids):
                    ids = tuple(ids)
                    real_demand(ids)
                    if account in ids:
                        demand.set()

                monkeypatch.setattr(worker, "_note_op_demand", note_demand)
                monkeypatch.setattr(worker, "_claim_available_accounts", observe_claim)
                monkeypatch.setattr(worker, "_BG_HOLD_POLL_S", 0.01)
                monkeypatch.setattr(worker, "_BG_HOLD_WAIT_S", 1.25)
                for release_name in ("_db_release", "_db_release_witnessed_background"):
                    if not hasattr(worker, release_name):
                        continue
                    original = getattr(worker, release_name)

                    async def hold_release(*args, original=original):
                        if account in args[-1]:
                            release_entered.set()
                            await release_gate.wait()
                        return await original(*args)

                    monkeypatch.setattr(worker, release_name, hold_release)

            loop_task = asyncio.create_task(worker.run(pool, None))
            try:
                async with TestClient(TestServer(app)) as client:
                    await asyncio.wait_for(waiting.wait(), 4)
                    # The signed HTTP submit follows an empty regular scan.
                    t0 = perf_counter()
                    response = await client.post(
                        "/api/miniapp/accounts/check",
                        json={"spambot": False},
                        headers={
                            "Authorization": "Bearer " + make_token(owner, secret)
                        },
                    )
                    doc = await response.json()
                    assert response.status == 200 and doc["ok"] is True, doc
                    assert doc["count"] == len(expected) and doc["spambot"] is False
                    op = int(doc["op_id"])
                if handoff:
                    # Lease contention begins after the actual executor has
                    # selected its owned rows, but before it tries to claim.
                    await asyncio.wait_for(selected.wait(), 4)
                    assert await worker.try_claim_account(account)
                    assert account in worker._accounts_in_use
                    resume_claim.set()
                    await asyncio.wait_for(demand.wait(), 4)
                    initial_attempt = await pool.fetchrow(
                        "SELECT started_at,claimed_by FROM operation_queue WHERE id=$1", op,
                    )
                    assert initial_attempt["started_at"] and initial_attempt["claimed_by"] == worker._WORKER_ID
                    releasing = asyncio.create_task(worker.release_accounts([account]))
                    await asyncio.wait_for(release_entered.wait(), 2)
                    # Cross several baseline polls while the ordinary release
                    # response is still held; no fake transport can be admitted.
                    await asyncio.sleep(0.16)
                    assert not probes
                    assert await pool.fetchval("SELECT in_operation FROM tg_accounts WHERE id=$1", account)
                    assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op) == "running"
                    release_gate.set()
                    await asyncio.wait_for(releasing, 2)
                async with asyncio.timeout(worker._POLL_INTERVAL + 4):
                    while True:
                        receipt = await pool.fetchrow(
                            "SELECT status,done_items,finished_at,started_at,result FROM operation_queue WHERE id=$1",
                            op,
                        )
                        if receipt and receipt["finished_at"] is not None:
                            break
                        await asyncio.sleep(0.01)
                elapsed = perf_counter() - t0
                print(
                    f"hint={use_hint}: signed HTTP submit to observed durable health receipt {elapsed:.3f} s"
                )
                assert tuple(receipt)[:2] == ("done", len(expected))
                assert sorted(probes) == sorted(expected)
                if handoff:
                    assert receipt["started_at"] == initial_attempt["started_at"]
                    result = receipt["result"]
                    if isinstance(result, str):
                        result = json.loads(result)
                    assert result["status_counts"]["alive_unchecked"] == 2
                    assert result["checked"] == 2 and result["not_claimed"] == 0
                    assert "ограничения не проверялись" in result["summary"]
                    journal = await pool.fetch(
                        "SELECT target,status,message FROM operation_log WHERE op_id=$1", op,
                    )
                    # Assert the exact two rows, including multiplicity, without
                    # requiring the database's collation to order punctuation.
                    assert sorted((r["target"], r["status"]) for r in journal) == [
                        (f"synthetic-health-idle-free:{owner}", "ok"),
                        (f"synthetic-health-idle:{owner}", "ok"),
                    ]
                    assert all("ограничения не проверялись" in r["message"] for r in journal)
                    async with asyncio.timeout(3):
                        while await pool.fetchval(
                            "SELECT EXISTS(SELECT 1 FROM tg_accounts WHERE id=ANY($1::int[]) AND in_operation)",
                            expected,
                        ):
                            await asyncio.sleep(0.01)
                    assert all(aid not in worker._accounts_in_use for aid in expected)
                assert (
                    await pool.fetchval(
                        "SELECT acc_status FROM tg_accounts WHERE id=$1",
                        account,
                    )
                    == "active"
                )
                # Раньше без подсказки проверка ждала круг поллера
                # (elapsed >= _POLL_INTERVAL - 1). Теперь её будит общий
                # будильник на постановку — тот же обычный разбор, только сразу.
                assert elapsed < worker._POLL_INTERVAL - 2
            finally:
                resume_claim.set()
                release_gate.set()
                if releasing:
                    await asyncio.gather(releasing, return_exceptions=True)
                loop_task.cancel()
                with suppress(asyncio.CancelledError):
                    await loop_task
                await asyncio.gather(
                    *list(worker._active_op_tasks), return_exceptions=True
                )
                if releasing is None and handoff:
                    await worker.release_accounts([account])
                await pool.execute(
                    "DELETE FROM operation_queue WHERE owner_id=$1", owner
                )
                await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", expected)
                await pool.execute("DELETE FROM platform_users WHERE user_id=$1", owner)
                await pool.execute(
                    "DELETE FROM executor_lease WHERE worker_id=$1", worker._WORKER_ID
                )
                worker.init_op_worker_pool(None)

    asyncio.run(run())


@pytest.mark.parametrize("blocked_on", ["table", "pool"])
def test_health_hint_yields_to_regular_scan_when_database_is_busy(
    monkeypatch, blocked_on
):
    from contextlib import AsyncExitStack
    from time import perf_counter

    async def scenario(pool, seed, claim, leased, called, _worker, _owner):
        op = await seed()
        await leased()
        async with AsyncExitStack() as stack:
            if blocked_on == "table":
                lock = await stack.enter_async_context(pool.acquire())
                await stack.enter_async_context(lock.transaction())
                await lock.execute(
                    "LOCK TABLE operation_queue IN ACCESS EXCLUSIVE MODE"
                )
            else:
                for _ in range(pool.get_max_size()):
                    await stack.enter_async_context(pool.acquire())

            t0 = perf_counter()
            await asyncio.wait_for(claim(health_hint_ids=(op,)), 1.0)
            delay = perf_counter() - t0
            print(f"hint bounded with {blocked_on} held: {delay:.3f} s")
            assert delay < 1.0
            assert called == []

        assert (
            await pool.fetchval(
                "SELECT status FROM operation_queue WHERE id=$1",
                op,
            )
            == "pending"
        ), "abandoning an optional hint must not leave a committed running row"
        await claim()
        assert called == [op], "the next normal scan still starts the queued check"

    asyncio.run(_exercise(monkeypatch, scenario))


def test_health_hint_launches_confirmed_claim_despite_pool_release_error(monkeypatch):
    from contextlib import asynccontextmanager

    async def scenario(pool, seed, claim, leased, called, worker, _owner):
        op = await seed()
        other = await seed()
        await leased()
        faults = []

        class ReleaseFaultPool:
            def __getattr__(self, attr):
                return getattr(pool, attr)

            @asynccontextmanager
            async def acquire(self, *, timeout=None):
                async with pool.acquire(timeout=timeout) as conn:
                    yield conn
                # The real transaction committed and this holder is back in
                # the pool. Inject only a failure reported after release.
                assert (
                    await pool.fetchval(
                        "SELECT status FROM operation_queue WHERE id=$1",
                        op,
                    )
                    == "running"
                )
                faults.append(op)
                raise TimeoutError("fixture pool reset after confirmed commit")

        await worker._process_pending(
            ReleaseFaultPool(), None, health_hint_ids=(op, other)
        )
        await asyncio.sleep(0)
        assert faults == [op]
        assert called == [op]
        assert (
            await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", other)
            == "pending"
        )
        await claim(health_hint_ids=(op,))
        assert called == [op]

    asyncio.run(_exercise(monkeypatch, scenario))


@pytest.mark.parametrize(
    "scenario_name", ["committed", "paused", "approval", "new_attempt", "rolled_back"]
)
def test_health_hint_reconciles_only_its_exact_unconfirmed_attempt(
    monkeypatch, scenario_name
):
    from contextlib import asynccontextmanager

    async def scenario(pool, seed, claim, leased, called, worker, owner):
        op = await seed()
        await leased()

        class CommitFaultConnection:
            def __init__(self, conn):
                self.conn = conn

            def __getattr__(self, attr):
                return getattr(self.conn, attr)

            @asynccontextmanager
            async def transaction(self):
                async with self.conn.transaction():
                    yield
                    if scenario_name == "rolled_back":
                        raise TimeoutError("fixture before PostgreSQL commit")
                raise TimeoutError(
                    "fixture after PostgreSQL commit, before confirmation"
                )

        class CommitFaultPool:
            @asynccontextmanager
            async def acquire(self, *, timeout=None):
                async with pool.acquire(timeout=timeout) as conn:
                    yield CommitFaultConnection(conn)

        ticket = await worker._process_pending(
            CommitFaultPool(), None, health_hint_ids=(op,)
        )
        await asyncio.sleep(0)
        assert called == [], "never launch from an unconfirmed commit"
        ticket_op, ticket_owner, ticket_started_at = ticket
        assert ticket_op == op and ticket_owner == owner
        state = await pool.fetchrow(
            "SELECT status,claimed_by,started_at FROM operation_queue WHERE id=$1", op
        )
        if scenario_name == "rolled_back":
            assert tuple(state) == ("pending", None, None)
        else:
            assert tuple(state) == (
                "running",
                worker._WORKER_ID,
                ticket_started_at,
            )

        if scenario_name == "paused":
            await pool.execute(
                "UPDATE operation_queue SET pause_requested=true WHERE id=$1", op
            )
        if scenario_name == "approval":
            await pool.execute(
                "UPDATE operation_queue SET requires_approval=true WHERE id=$1", op
            )
        if scenario_name == "new_attempt":
            await pool.execute(
                "UPDATE operation_queue SET started_at=started_at+interval '1 second' WHERE id=$1",
                op,
            )

        if scenario_name == "rolled_back":
            async with pool.acquire() as conn, conn.transaction():
                # A replay of the exact write is now in flight: other sessions
                # still see pending until its acknowledgement becomes possible.
                await conn.execute(
                    "UPDATE operation_queue SET status='running',claimed_by=$2,started_at=$3 WHERE id=$1",
                    op,
                    worker._WORKER_ID,
                    ticket_started_at,
                )
                assert (
                    await pool.fetchval(
                        "SELECT status FROM operation_queue WHERE id=$1", op
                    )
                    == "pending"
                )
                assert not await worker._restore_unconfirmed_health_claim(
                    pool, ticket
                ), (
                    "an unresolved row lock must keep the ticket even if the visible row is pending"
                )
            assert (
                await pool.fetchval(
                    "SELECT status FROM operation_queue WHERE id=$1", op
                )
                == "running"
            )
        assert await worker._restore_unconfirmed_health_claim(pool, ticket)
        assert await worker._restore_unconfirmed_health_claim(pool, ticket), (
            "retry must be idempotent"
        )
        assert called == [], "reconciliation must not launch a handler"
        restored = await pool.fetchrow(
            "SELECT status,claimed_by,started_at FROM operation_queue WHERE id=$1", op
        )
        match scenario_name:
            case "new_attempt":
                from datetime import timedelta

                assert tuple(restored) == (
                    "running",
                    worker._WORKER_ID,
                    ticket_started_at + timedelta(seconds=1),
                )
                await claim()
                assert called == [], (
                    "a newer attempt must not be released or dispatched"
                )
                return
            case "paused":
                assert tuple(restored) == ("paused", None, None)
                await claim()
                assert called == []
                await pool.execute(
                    "UPDATE operation_queue SET status='pending',pause_requested=false WHERE id=$1",
                    op,
                )
            case "approval":
                assert tuple(restored) == ("waiting_approval", None, None)
                await claim()
                assert called == []
                await pool.execute(
                    "UPDATE operation_queue SET status='pending',requires_approval=false WHERE id=$1",
                    op,
                )
            case _:
                assert tuple(restored) == ("pending", None, None)

        await claim()
        await claim()
        assert called == [op], "only a subsequent normal scan can launch exactly once"

    asyncio.run(_exercise(monkeypatch, scenario))
