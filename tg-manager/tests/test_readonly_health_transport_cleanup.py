"""A defensive read must not surrender its existing authorization during teardown."""
import asyncio
from types import SimpleNamespace

import pytest


class _Client:
    def __init__(self):
        self.connected = False
        self.closing = asyncio.Event()
        self.unblock = asyncio.Event()
        self.close_calls = 0
        self.fail_first_close = False
        self.fail_connect = False

    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connected = True
        if self.fail_connect:
            raise ConnectionError("synthetic failure after socket opens")

    async def get_me(self):
        return SimpleNamespace(id=1, first_name="fixture", username=None)

    async def disconnect(self):
        self.close_calls += 1
        self.closing.set()
        if self.fail_first_close and self.close_calls == 1:
            raise ConnectionError("synthetic lost close acknowledgement")
        await self.unblock.wait()
        self.connected = False

    async def log_out(self):
        pytest.fail("diagnostic must not revoke the Telegram authorization")


@pytest.mark.asyncio
async def test_cancellation_does_not_discard_transport_close(monkeypatch):
    from services import account_manager as am

    session, acc = "synthetic-existing-health-auth", {"id": 53}
    key = am._session_key(session, acc)
    client = _Client()
    launched = 0

    def make(*_args, **_kwargs):
        nonlocal launched
        launched += 1
        return client

    monkeypatch.setattr(am, "_make_client", make)
    probe = asyncio.create_task(am.check_account_status_full(session, acc, check_spambot=False))
    try:
        await asyncio.wait_for(client.closing.wait(), 1)
        probe.cancel()
        with pytest.raises(asyncio.CancelledError):
            await probe
        assert not am._try_acquire_session(key)
        client.unblock.set()
        async with asyncio.timeout(0.5):
            while client.connected:
                await asyncio.sleep(0)
        assert am._try_acquire_session(key), "acknowledged close did not release exact reservation"
        assert launched == 1 and client.close_calls == 1
    finally:
        client.unblock.set()
        am._release_session(key)


@pytest.mark.asyncio
async def test_ambiguous_disconnect_denies_second_client_and_recovers_on_same_transport(monkeypatch):
    from services import account_manager as am

    monkeypatch.setattr(am, "_HEALTH_CLOSE_RETRY_BACKOFF_S", 0)
    session, acc = "synthetic-health-ambiguous-close", {"id": 54}
    key = am._session_key(session, acc)
    client = _Client()
    client.fail_first_close = True
    launched = 0

    def make(*_args, **_kwargs):
        nonlocal launched
        launched += 1
        return client

    monkeypatch.setattr(am, "_make_client", make)
    try:
        first = await am.check_account_status_full(session, acc, check_spambot=False)
        assert first["status"] == "active" and client.connected
        assert not am._try_acquire_session(key), "released a still-connected prior client"
        second = await am.check_account_status_full(session, acc, check_spambot=False)
        assert second["session_busy"] and launched == 1
        client.unblock.set()
        async with asyncio.timeout(0.5):
            while client.connected:
                await asyncio.sleep(0)
        assert am._try_acquire_session(key)
        assert client.close_calls == 2
    finally:
        client.unblock.set()
        am._release_session(key)


@pytest.mark.asyncio
async def test_bounded_cleanup_wait_cannot_open_second_transport(monkeypatch):
    from services import account_manager as am

    monkeypatch.setattr(am, "_HEALTH_CLOSE_WAIT_S", 0.02)
    session, acc = "synthetic-health-close-timeout", {"id": 56}
    key = am._session_key(session, acc)
    client = _Client()
    opens = []

    def make(*_args, **_kwargs):
        opens.append(1)
        return client

    monkeypatch.setattr(am, "_make_client", make)
    try:
        assert (await asyncio.wait_for(
            am.check_account_status_full(session, acc, check_spambot=False), 0.5))["status"] == "active"
        am._release_session(key)  # a legacy holder/reaper loses its old marker
        assert not am._try_acquire_session(key)
        for _ in range(3):
            result = await am.check_account_status_full(session, acc, check_spambot=False)
            assert result["session_busy"] and "не подтверждено" in result["reason"]
        assert opens == [1] and client.close_calls == 1 and client.connected
        client.unblock.set()
        async with asyncio.timeout(0.5):
            while client.connected:
                await asyncio.sleep(0)
        assert am._try_acquire_session(key)
    finally:
        client.unblock.set()
        am._release_session(key)


@pytest.mark.asyncio
async def test_failed_connect_that_opened_transport_still_closes_same_client(monkeypatch):
    from services import account_manager as am

    session, acc = "synthetic-open-before-connect-error", {"id": 55}
    key = am._session_key(session, acc)
    client = _Client()
    client.fail_connect = True
    client.unblock.set()
    monkeypatch.setattr(am, "_make_client", lambda *_args, **_kwargs: client)
    try:
        result = await am.check_account_status_full(session, acc, check_spambot=False)
        assert result["status"] == "unknown"
        assert not client.connected and client.close_calls == 1
        assert am._try_acquire_session(key)
    finally:
        am._release_session(key)


@pytest.mark.asyncio
async def test_next_queued_health_read_stays_out_until_teardown_is_confirmed(monkeypatch):
    import json
    import os
    from urllib.parse import urlsplit

    import asyncpg

    from database import db
    from services import account_health, account_manager as am, op_worker as worker

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}
    owner, stored = 9718487, "synthetic-health-queue-timeout"
    first, recovered = _Client(), _Client()
    recovered.unblock.set()
    opens = []

    async def nothing(*_args, **_kwargs):
        return None

    def make(session, *_args, **_kwargs):
        opens.append(session)
        if len(opens) == 1:
            return first
        assert not first.connected, "a second transport was opened before old cleanup"
        return recovered

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(db, "notify_if_enabled", nothing)
    monkeypatch.setattr(worker, "_notify_operation_accepted", nothing)
    monkeypatch.setattr(account_health, "load_from_db", nothing)
    monkeypatch.setattr(am, "_make_client", make)
    monkeypatch.setattr(am, "_HEALTH_CLOSE_WAIT_S", 0.02)
    # Изоляция от соседей по части CI: воркер — общий модуль, и операция,
    # которую другой файл оставил «активной» в этом процессе или «ожидающей» в
    # базе той же части, занимала единственный слот (slot_cap=1) — тогда наша
    # операция не запускалась и проверка падала не по своей причине. Какие
    # файлы окажутся соседями, решает раскладка tests/sharding.py: она меняется
    # с каждым новым файлом тестов.
    monkeypatch.setattr(worker, "_active_op_ids", set())
    monkeypatch.setattr(worker, "_active_op_tasks", set())
    monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        parked = [r["id"] for r in await pool.fetch(
            "UPDATE operation_queue SET status='paused' WHERE status='pending' AND owner_id<>$1 "
            "RETURNING id", owner)]
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")
        await pool.execute("INSERT INTO platform_users(user_id,settings_json) VALUES($1,'{}')", owner)
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status) "
            "VALUES($1,'fixture-health-slow-close',$2,TRUE,'active') RETURNING id", owner, stored,
        )
        ids = []
        worker.init_op_worker_pool(pool)

        async def run():
            oid = await pool.fetchval(
                "INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items) "
                "VALUES($1,'check_accounts_health','pending',$2::jsonb,1,0) RETURNING id",
                owner, json.dumps({"account_ids": [aid], "check_spambot": False}),
            )
            ids.append(oid)
            # Потолок — «одна операция СВЕРХ уже занятых слотов». Голый slot_cap=1
            # отдавал проход впустую, если в _active_op_ids остался хвост
            # соседнего теста по этой же части CI: слотов «ноль», операция не
            # стартует, и падал распаковщик ниже, а не то, что здесь проверяют.
            # Проход берёт из очереди и чужие pending-строки, оставленные
            # соседями по этой же части CI, а голый slot_cap=1 отдавал
            # единственный слот первой попавшейся. Поэтому зовём проход, пока
            # не стартует именно наша, каждый раз давая слот сверх занятых.
            started: list = []
            for _ in range(20):
                cap = 1 + len(worker._active_op_ids)
                await worker._process_pending(pool, None, slot_cap=cap)
                started = [t for t in worker._active_op_tasks
                           if t.get_name() == f"op:{oid}"]
                if started:
                    break
                await asyncio.sleep(0.05)
            assert len(started) == 1, (
                f"операция {oid} не стартовала: активны "
                f"{sorted(worker._active_op_ids)}")
            task = started[0]
            await asyncio.wait_for(asyncio.shield(task), 5)
            row = await pool.fetchrow("SELECT status, result FROM operation_queue WHERE id=$1", oid)
            return row["status"], json.loads(row["result"])

        try:
            status, receipt = await run()
            assert status == "done" and receipt["checked"] == 1 and first.connected
            status, receipt = await run()
            assert status == "partial" and receipt["checked"] == 0 and opens == [stored]
            assert receipt["status_counts"] == {"session_busy": 1}
            first.unblock.set()
            async with asyncio.timeout(0.5):
                while first.connected:
                    await asyncio.sleep(0)
            status, receipt = await run()
            assert status == "done" and receipt["checked"] == 1
            assert opens == [stored, stored] and recovered.close_calls == 1
        finally:
            first.unblock.set()
            await pool.execute("UPDATE operation_queue SET status='pending' WHERE id=ANY($1::bigint[])", parked)
            await pool.execute("DELETE FROM operation_queue WHERE id=ANY($1::bigint[])", ids)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            await pool.execute("DELETE FROM platform_users WHERE user_id=$1", owner)
            worker.init_op_worker_pool(None)
