"""Admission reads never authorize external work on an unverified private roster."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest

_OWNER = 68120921
_ACCOUNTS = [9031, 9032]


@pytest.fixture
def factory(monkeypatch):
    from services import account_manager
    from services import op_worker as worker

    claim = AsyncMock(
        side_effect=AssertionError("Unverified roster must not claim a session")
    )
    transport = AsyncMock(
        side_effect=AssertionError("Telegram calls are forbidden here")
    )
    monkeypatch.setattr(worker, "try_claim_accounts", claim)
    monkeypatch.setattr(account_manager, "create_channel", transport)
    monkeypatch.setattr(account_manager, "_make_client", transport)
    monkeypatch.setattr(
        worker, "_owner_stopped_accounts", AsyncMock(return_value=set())
    )
    return worker, claim, transport


def _params(*, private=True):
    from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY

    params = {
        "title": "North",
        "name_mode": "none",
        "channel_count": 3,
        "account_ids": list(_ACCOUNTS),
    }
    if private:
        params[PRIVATE_ROSTER_VERSION_KEY] = True
    return params


def _assert_wait(result, claim, transport):
    assert result["status"] == "requeue"
    assert result["factory_unconfirmed"] is True
    assert result["reason"] and "план" in result["reason"].lower()
    assert not result.get("factory_wait"), (
        "An unknown lookup is not a proven lease wait"
    )
    claim.assert_not_called()
    transport.assert_not_called()


@pytest.mark.parametrize("fault", [TimeoutError, asyncpg.PostgresConnectionError])
def test_confirmed_private_initial_read_failure_waits_without_external_action(
    monkeypatch, factory, fault
):
    worker, claim, transport = factory
    select = AsyncMock(
        side_effect=fault("fixture transport details must stay internal")
    )
    monkeypatch.setattr(worker.resource_selector, "select_all_active", select)
    params = _params()

    result = asyncio.run(
        worker._exec_bulk_create_channels_multi(object(), None, 901, _OWNER, params)
    )

    _assert_wait(result, claim, transport)
    assert "fixture transport" not in result["reason"]
    assert params == _params()
    assert select.await_args.args[1] == _OWNER
    assert select.await_args.kwargs["include_ids"] == _ACCOUNTS


def test_confirmed_private_cannot_infer_missing_account_when_followup_read_fails(
    monkeypatch, factory
):
    worker, claim, transport = factory
    select = AsyncMock(return_value=[{"id": _ACCOUNTS[0]}])
    monkeypatch.setattr(worker.resource_selector, "select_all_active", select)

    class Pool:
        fetchrow = AsyncMock(side_effect=TimeoutError("synthetic DB failure"))
        execute = AsyncMock(
            side_effect=AssertionError("Must not overwrite existing progress")
        )

    pool = Pool()
    result = asyncio.run(
        worker._exec_bulk_create_channels_multi(pool, None, 902, _OWNER, _params())
    )

    _assert_wait(result, claim, transport)
    assert pool.fetchrow.await_args.args[1:] == (_OWNER, [_ACCOUNTS[1]])
    pool.execute.assert_not_called()


def test_known_permanent_unavailability_keeps_a_confirmed_partial_result(
    monkeypatch, factory
):
    worker, claim, transport = factory
    monkeypatch.setattr(
        worker.resource_selector,
        "select_all_active",
        AsyncMock(
            return_value=[
                {"id": _ACCOUNTS[0]},
            ]
        ),
    )
    monkeypatch.setattr(worker, "completed_steps", AsyncMock(return_value={1, 2, 99}))
    from services import account_clearance

    explanation = "Для операции не подходит: отключённый аккаунт"
    explain = AsyncMock(return_value=explanation)
    monkeypatch.setattr(account_clearance, "explain_unavailable", explain)

    class Pool:
        fetchrow = AsyncMock(return_value={"n": 0, "seconds": None})
        execute = AsyncMock(return_value="UPDATE 1")

    pool = Pool()
    result = asyncio.run(
        worker._exec_bulk_create_channels_multi(pool, None, 903, _OWNER, _params())
    )

    assert result["status"] == "partial" and result["ok"] == 2 and result["failed"] == 4
    assert not result.get("factory_unconfirmed")
    assert explanation in result["summary"]
    assert pool.execute.await_args.args[1:] == (6, 2, 903)
    assert explain.await_args.args[1] == _OWNER
    assert explain.await_args.args[3] == [_ACCOUNTS[1]]
    claim.assert_not_called()
    transport.assert_not_called()


def test_nonprivate_selector_failure_keeps_existing_propagation(monkeypatch, factory):
    worker, claim, transport = factory
    select = AsyncMock(side_effect=TimeoutError("fixture transient error"))
    monkeypatch.setattr(worker.resource_selector, "select_all_active", select)

    with pytest.raises(TimeoutError, match="fixture transient error"):
        asyncio.run(
            worker._exec_bulk_create_channels_multi(
                object(), None, 904, _OWNER, _params(private=False)
            )
        )

    claim.assert_not_called()
    transport.assert_not_called()


@asynccontextmanager
async def _rollback(conn):
    tx = conn.transaction()
    await tx.start()
    try:
        yield
    finally:
        await tx.rollback()


_DSN = os.getenv("INFRAGRAM_TEST_DSN")


@pytest.mark.skipif(not _DSN, reason="requires disposable PostgreSQL")
@pytest.mark.parametrize(
    "change",
    [
        "old_stamp",
        "old_worker",
        "wrong_owner",
        "paused",
        "cancelled",
        "wrong_type",
        "no_private_marker",
    ],
)
def test_unconfirmed_wait_cannot_requeue_a_successor_or_stopped_operation(
    factory, change
):
    worker, claim, transport = factory
    assert urlsplit(_DSN).hostname in {"127.0.0.1", "::1", "localhost"}

    async def run():
        conn = await asyncpg.connect(_DSN)
        try:
            async with _rollback(conn):
                # An apparent timeout makes it even more important to fence the
                # old attempt; a terminal repair must not touch the successor.
                op, stamp = await conn.fetchrow(
                    "INSERT INTO operation_queue(owner_id,op_type,params,status,total_items,done_items,"
                    "started_at,claimed_by,acct_wait_since,last_error) "
                    "VALUES($1,$5,$2::jsonb,$3,6,2,now(),$4,"
                    "now()-interval '3 hours','prior wait') RETURNING id,started_at",
                    _OWNER,
                    json.dumps(_params(private=change != "no_private_marker")),
                    change if change in {"paused", "cancelled"} else "running",
                    "other-test-worker"
                    if change == "old_worker"
                    else worker._WORKER_ID,
                    "check_accounts_health"
                    if change == "wrong_type"
                    else "bulk_create_channels",
                )
                query = "SELECT status,done_items,scheduled_for,acct_wait_since,last_error,finished_at FROM operation_queue WHERE id=$1"
                before = await conn.fetchrow(query, op)
                await worker._requeue_op_no_accounts(
                    conn,
                    op,
                    owner_id=_OWNER + (1 if change == "wrong_owner" else 0),
                    factory_claimed_at=stamp - timedelta(seconds=1)
                    if change == "old_stamp"
                    else stamp,
                    factory_unconfirmed=True,
                    reason="План сохранён: проверка не подтверждена.",
                )
                assert await conn.fetchrow(query, op) == before
        finally:
            await conn.close()

    asyncio.run(run())
    claim.assert_not_called()
    transport.assert_not_called()


@pytest.mark.skipif(not _DSN, reason="requires disposable PostgreSQL")
def test_current_unconfirmed_wait_preserves_progress_plan_and_oldest_wait(factory):
    worker, claim, transport = factory
    assert urlsplit(_DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    reason = "План сохранён: проверка не подтверждена."

    async def run():
        conn = await asyncpg.connect(_DSN)
        try:
            async with _rollback(conn):
                plan = json.dumps(_params())
                op, stamp, first_wait = await conn.fetchrow(
                    "INSERT INTO operation_queue(owner_id,op_type,params,status,total_items,done_items,"
                    "started_at,claimed_by,acct_wait_since,retry_count) "
                    "VALUES($1,'bulk_create_channels',$2::jsonb,'running',6,2,"
                    "now(),$3,now()-interval '2 seconds',1) RETURNING id,started_at,acct_wait_since",
                    _OWNER,
                    plan,
                    worker._WORKER_ID,
                )
                await worker._requeue_op_no_accounts(
                    conn,
                    op,
                    owner_id=_OWNER,
                    factory_claimed_at=stamp,
                    factory_unconfirmed=True,
                    reason=reason,
                )
                row = await conn.fetchrow(
                    "SELECT status,total_items,done_items,started_at,finished_at,acct_wait_since,"
                    "last_error,retry_count,params,extract(epoch from scheduled_for-now()) AS delay "
                    "FROM operation_queue WHERE id=$1",
                    op,
                )
                assert (row["status"], row["done_items"], row["total_items"]) == (
                    "pending",
                    2,
                    6,
                )
                assert row["acct_wait_since"] == first_wait and row["retry_count"] == 1
                assert row["last_error"] == reason
                assert json.loads(row["params"]) == json.loads(plan)
                assert row["started_at"] is None and row["finished_at"] is None
                assert 89 <= row["delay"] <= 91, "Existing wait cadence must not change"
        finally:
            await conn.close()

    asyncio.run(run())
    claim.assert_not_called()
    transport.assert_not_called()


@pytest.mark.skipif(not _DSN, reason="requires disposable PostgreSQL")
def test_exact_unconfirmed_wait_pauses_at_deadline_without_losing_resume(
    factory, monkeypatch
):
    worker, claim, transport = factory
    assert urlsplit(_DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    monkeypatch.setattr(worker, "_announce_op_outcome", AsyncMock())
    monkeypatch.setattr(worker, "_notify_owner_about_op", AsyncMock())

    async def run():
        conn = await asyncpg.connect(_DSN)
        try:
            async with _rollback(conn):
                reason = "План сохранён: проверка не подтверждена."
                op, stamp = await conn.fetchrow(
                    "INSERT INTO operation_queue(owner_id,op_type,params,status,total_items,done_items,"
                    "started_at,claimed_by,acct_wait_since,last_error) "
                    "VALUES($1,'bulk_create_channels',$2::jsonb,'running',6,1,"
                    "now(),$3,now()-interval '3 hours',$4) RETURNING id,started_at",
                    _OWNER,
                    json.dumps(_params()),
                    worker._WORKER_ID,
                    reason,
                )
                await conn.execute(
                    "INSERT INTO operation_log(op_id,step_num,target,status,message) "
                    "VALUES($1,1,'target-1','ok','channel_id=123456')",
                    op,
                )
                await worker._requeue_op_no_accounts(
                    conn,
                    op,
                    owner_id=_OWNER,
                    factory_claimed_at=stamp,
                    factory_unconfirmed=True,
                    reason=reason,
                )
                row = await conn.fetchrow(
                    "SELECT status,done_items,acct_wait_since,finished_at,error_msg,last_error,"
                    "result,claimed_by,started_at,scheduled_for,pause_requested "
                    "FROM operation_queue WHERE id=$1",
                    op,
                )
                assert row["status"] == "paused" and row["done_items"] == 1
                for field in (
                    "finished_at",
                    "acct_wait_since",
                    "error_msg",
                    "claimed_by",
                    "started_at",
                    "scheduled_for",
                    "result",
                ):
                    assert row[field] is None, field
                assert row["pause_requested"] is False, (
                    "the system must not impersonate a user pause"
                )
                assert "план и прогресс сохранены" in row["last_error"]
                assert "занят" not in row["last_error"]
                assert (
                    await conn.fetchval(
                        "SELECT count(*) FROM operation_log WHERE op_id=$1 AND status='ok'",
                        op,
                    )
                    == 1
                )
                worker._announce_op_outcome.assert_not_called()
                worker._notify_owner_about_op.assert_not_called()
        finally:
            await conn.close()

    asyncio.run(run())
    claim.assert_not_called()
    transport.assert_not_called()


@pytest.mark.skipif(not _DSN, reason="requires disposable PostgreSQL")
@pytest.mark.parametrize(
    ("pause_requested", "requires_approval", "expected"),
    [
        (True, False, "paused"),
        (False, True, "waiting_approval"),
        (True, True, "paused"),
    ],
)
def test_owner_intent_wins_over_wait_budget(
    factory, pause_requested, requires_approval, expected
):
    worker, claim, transport = factory
    assert urlsplit(_DSN).hostname in {"127.0.0.1", "::1", "localhost"}

    async def run():
        conn = await asyncpg.connect(_DSN)
        try:
            async with _rollback(conn):
                op, stamp, schedule = await conn.fetchrow(
                    "INSERT INTO operation_queue(owner_id,op_type,params,status,total_items,done_items,"
                    "started_at,claimed_by,acct_wait_since,scheduled_for,pause_requested,requires_approval) "
                    "VALUES($1,'bulk_create_channels',$2::jsonb,'running',6,1,"
                    "now(),$3,now()-interval '3 hours',now()+interval '4 hours',$4,$5) "
                    "RETURNING id,started_at,scheduled_for",
                    _OWNER,
                    json.dumps(_params()),
                    worker._WORKER_ID,
                    pause_requested,
                    requires_approval,
                )
                await worker._requeue_op_no_accounts(
                    conn,
                    op,
                    owner_id=_OWNER,
                    factory_claimed_at=stamp,
                    factory_unconfirmed=True,
                    reason="План сохранён: проверка не подтверждена.",
                )
                row = await conn.fetchrow(
                    "SELECT status,done_items,started_at,acct_wait_since,finished_at,scheduled_for "
                    "FROM operation_queue WHERE id=$1",
                    op,
                )
                assert row["status"] == expected and row["done_items"] == 1
                assert row["scheduled_for"] == schedule
                assert all(
                    row[col] is None
                    for col in ("started_at", "acct_wait_since", "finished_at")
                )
        finally:
            await conn.close()

    asyncio.run(run())
    claim.assert_not_called()
    transport.assert_not_called()


@pytest.mark.skipif(not _DSN, reason="requires disposable PostgreSQL")
def test_pause_arriving_while_the_deadline_is_closing_cannot_be_overwritten(
    factory, monkeypatch
):
    worker, claim, transport = factory
    assert urlsplit(_DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    announce = AsyncMock()
    monkeypatch.setattr(worker, "_announce_op_outcome", announce)

    async def run():
        conn = await asyncpg.connect(_DSN)
        try:
            async with _rollback(conn):
                original = worker._retrying_execute

                async def execute_and_request_pause(pool, sql, *args, **kwargs):
                    if kwargs.get("where") == "private_factory_wait_pause":
                        # Owner pause arrives after the original scoped read.
                        await conn.execute(
                            "UPDATE operation_queue SET pause_requested=true,"
                            "last_error='owner pause' WHERE id=$1",
                            args[0],
                        )
                    return await original(pool, sql, *args, **kwargs)

                monkeypatch.setattr(
                    worker, "_retrying_execute", execute_and_request_pause
                )
                op, stamp = await conn.fetchrow(
                    "INSERT INTO operation_queue(owner_id,op_type,params,status,total_items,done_items,"
                    "started_at,claimed_by,acct_wait_since) "
                    "VALUES($1,'bulk_create_channels',$2::jsonb,'running',6,0,"
                    "now(),$3,now()-interval '3 hours') RETURNING id,started_at",
                    _OWNER,
                    json.dumps(_params()),
                    worker._WORKER_ID,
                )
                await worker._requeue_op_no_accounts(
                    conn,
                    op,
                    owner_id=_OWNER,
                    factory_claimed_at=stamp,
                    factory_unconfirmed=True,
                    reason="План сохранён: проверка не подтверждена.",
                )
                row = await conn.fetchrow(
                    "SELECT status,pause_requested,finished_at,error_msg,last_error FROM operation_queue WHERE id=$1",
                    op,
                )
                assert row["pause_requested"] and row["status"] == "paused"
                assert row["finished_at"] is None and row["error_msg"] is None
                assert row["last_error"] == "owner pause"
        finally:
            await conn.close()

    asyncio.run(run())
    claim.assert_not_called()
    transport.assert_not_called()
    announce.assert_not_called()


@pytest.mark.skipif(not _DSN, reason="requires disposable PostgreSQL")
def test_signed_resume_does_not_count_or_create_a_durable_step_twice(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import account_manager, brand_injection, mini_app_api, op_worker
    from services.mini_app_auth import make_token

    assert urlsplit(_DSN).hostname in {"127.0.0.1", "::1", "localhost"}
    owner = _OWNER + 909
    secret = "1:factory-scoped-manual-resume-fixture"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(op_worker, "_shutting_down", False)
    monkeypatch.setattr(op_worker, "circuit_breaker_status", AsyncMock(return_value={}))
    monkeypatch.setattr(
        op_worker._infra_mem, "is_account_quarantined", AsyncMock(return_value=False)
    )
    monkeypatch.setattr(op_worker, "bounded_flood_sleep", AsyncMock())
    monkeypatch.setattr(op_worker.session_simulator, "typing_delay", AsyncMock())
    monkeypatch.setattr(op_worker.session_simulator, "chaos_factor", lambda: 1.0)
    monkeypatch.setattr(account_manager, "prime_account_transport", AsyncMock())
    monkeypatch.setattr(
        brand_injection, "is_user_free_tier", AsyncMock(return_value=False)
    )
    monkeypatch.setattr(op_worker, "_notify_operation_accepted", AsyncMock())
    monkeypatch.setattr(op_worker, "_notify_owner_about_op", AsyncMock())

    def forbidden_client(*_args, **_kwargs):
        pytest.fail("Live Telegram transport is forbidden")

    monkeypatch.setattr(account_manager, "_make_client", forbidden_client)

    async def run():
        calls = []
        observed_done = []
        monkeypatch.setattr(op_worker, "_active_lock", asyncio.Lock())
        monkeypatch.setattr(op_worker, "_active_op_ids", set())
        monkeypatch.setattr(op_worker, "_active_op_tasks", set())
        monkeypatch.setattr(op_worker, "_op_started_mono", {})
        async with asyncpg.create_pool(_DSN, min_size=1, max_size=6) as pool:
            monkeypatch.setattr(op_worker, "_db_pool", pool)
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)", owner)
            roster = []
            for suffix in ("first", "second"):
                aid = await pool.fetchval(
                    "INSERT INTO tg_accounts(owner_id,phone,session_str,trust_score) "
                    "VALUES($1,$2,'fixture',.8) RETURNING id",
                    owner,
                    f"resume:{owner}:{suffix}",
                )
                roster.append(aid)
            params = {
                **_params(),
                "channel_count": 2,
                "name_mode": "num",
                "account_ids": roster,
            }
            op = await pool.fetchval(
                "INSERT INTO operation_queue(owner_id,op_type,params,status,total_items,"
                "done_items,last_error) VALUES($1,'bulk_create_channels',$2::jsonb,"
                "'paused',4,1,'План сохранён.') RETURNING id",
                owner,
                json.dumps(params),
            )
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status,message) "
                "VALUES($1,1,'North 1','ok','channel_id=936001')",
                op,
            )

            async def create_channel(
                session, title, *, about, megagroup, _acc, brand_promo
            ):
                assert (
                    session == "fixture"
                    and not brand_promo
                    and _acc["owner_id"] == owner
                )
                calls.append((_acc["id"], title))
                observed_done.append(
                    await pool.fetchval(
                        "SELECT done_items FROM operation_queue WHERE id=$1", op
                    )
                )
                return {"channel_id": 936001 + len(calls), "access_hash": 1}

            monkeypatch.setattr(account_manager, "create_channel", create_channel)
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            try:
                async with TestClient(TestServer(app)) as client:
                    response = await client.post(
                        f"/api/miniapp/operation/{op}/resume",
                        headers={
                            "Authorization": f"Bearer {make_token(owner, secret)}"
                        },
                    )
                    assert response.status == 200, await response.text()
                    assert (await response.json())["status"] == "pending"
                assert (
                    await pool.fetchval(
                        "SELECT done_items FROM operation_queue WHERE id=$1", op
                    )
                    == 1
                )
                await op_worker._process_pending(pool, None)
                tasks = tuple(
                    t for t in op_worker._active_op_tasks if t.get_name() == f"op:{op}"
                )
                if tasks:
                    await asyncio.wait_for(asyncio.gather(*tasks), timeout=8)
                assert calls == [
                    (roster[1], "North 2"),
                    (roster[0], "North 3"),
                    (roster[1], "North 4"),
                ]
                assert observed_done == [1, 2, 3], (
                    "Each prior step contributes to progress once"
                )
                row = await pool.fetchrow(
                    "SELECT status,done_items,total_items,params FROM operation_queue WHERE id=$1",
                    op,
                )
                assert (row["status"], row["done_items"], row["total_items"]) == (
                    "done",
                    4,
                    4,
                )
                assert json.loads(row["params"]) == params
                journal = await pool.fetch(
                    "SELECT step_num,message FROM operation_log WHERE op_id=$1 AND status='ok' ORDER BY step_num",
                    op,
                )
                assert [r["step_num"] for r in journal] == [1, 2, 3, 4]
                assert journal[0]["message"] == "channel_id=936001"
            finally:
                await pool.execute("DELETE FROM operation_queue WHERE id=$1", op)
                await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", owner)
                await pool.execute("DELETE FROM platform_users WHERE user_id=$1", owner)

    asyncio.run(run())
