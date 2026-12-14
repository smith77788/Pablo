"""Test only receipt-pending refusal with a loopback database and synthetic health."""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_pending_receipt_is_a_conflict_without_queue_or_quota_admission(monkeypatch):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN", "")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    from services import mini_app_api, mini_app_operations, operation_bus
    from services.mini_app_auth import make_token

    owner, secret = 9724461, "local-pending-receipt"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    bearer = {"Authorization": "Bearer " + make_token(owner, secret)}

    async def no_charge(*_args, **_kwargs):
        raise AssertionError("a receipt-pending operation must never reach quota admission")

    monkeypatch.setattr(operation_bus, "_enforce_min_plan", no_charge)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        oid = await pool.fetchval(
            """INSERT INTO operation_queue (
                 owner_id, op_type, status, params, total_items, done_items,
                 started_at, finished_at, dead_letter_receipt_due_at)
               VALUES ($1,'check_accounts_health','failed','{}',3,2,
                       now()-interval '40 minutes',now(),now())
               RETURNING id""", owner,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        try:
            async with TestClient(TestServer(app)) as client:
                paths = [
                    ("POST", f"/api/miniapp/operation/{oid}/retry"),
                    ("POST", f"/api/miniapp/operation/{oid}/clone"),
                    ("GET", f"/api/miniapp/operation/{oid}/editable"),
                    ("POST", "/api/miniapp/operations/retry_failed"),
                ]
                for method, path in paths:
                    kwargs = {"json": {}} if method == "POST" else {}
                    async with client.request(method, path, headers=bearer, **kwargs) as response:
                        body = await response.text()
                        assert response.status == 409, (path, body)
                        assert "итог ещё не сохранён" in body
                denied = await operation_bus.resubmit_one(pool, owner, oid)
                assert denied["code"] == 409 and not denied["ok"]
                assert "итог ещё не сохранён" in denied["reason"]

            rows = await pool.fetch("SELECT id,status,result FROM operation_queue WHERE owner_id=$1", owner)
            assert [tuple(r) for r in rows] == [(oid, "failed", None)]
            await pool.execute(
                """UPDATE operation_queue SET dead_letter_receipt_due_at=NULL,
                          result='{"status":"partial","ok":2,"failed":0}'::jsonb,status='partial'
                    WHERE id=$1 AND owner_id=$2""", oid, owner,
            )
            reopened_app = web.Application()
            mini_app_operations.setup_routes(reopened_app, pool)
            async with TestClient(TestServer(reopened_app)) as client:
                async with client.get(f"/api/miniapp/operation/{oid}/editable", headers=bearer) as response:
                    assert response.status == 200, await response.text()
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)


@pytest.mark.asyncio
async def test_legacy_bot_publication_retry_stops_before_reading_targets(monkeypatch):
    """The older bot handler has no persisted lineage; it must deny at source."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from bot.handlers.mass_publish import cb_mpub_retry_failed
    from services import operation_bus

    class OnlySource:
        async def fetchrow(self, sql, *args):
            assert "owner_id=$2" in sql and "op_type='mass_publish'" in sql
            assert args == (345, 9724461)
            return {"params": {}, "status": "failed", "receipt_pending": True}

        async def fetch(self, *_args):
            pytest.fail("pending source must stop before the targets are enumerated")

    submit = AsyncMock()
    monkeypatch.setattr(operation_bus, "submit", submit)
    callback = SimpleNamespace(
        answer=AsyncMock(), message=SimpleNamespace(edit_text=AsyncMock()),
        from_user=SimpleNamespace(id=9724461),
    )
    await cb_mpub_retry_failed(callback, SimpleNamespace(target_id=345), OnlySource())
    submit.assert_not_awaited()
    callback.message.edit_text.assert_awaited_once()
    assert "итог ещё не сохранён" in callback.message.edit_text.await_args.args[0]


@pytest.mark.asyncio
async def test_locked_terminal_source_returns_unavailable_without_enqueue(monkeypatch):
    import asyncio

    dsn = os.environ.get("INFRAGRAM_TEST_DSN", "")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    from services import mini_app_api, mini_app_operations, operation_bus
    from services.mini_app_auth import make_token

    owner, secret = 9724462, "local-blocked-receipt"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with asyncpg.create_pool(dsn, min_size=2, max_size=5) as pool:
        oid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id, op_type, status, params, total_items, done_items)
               VALUES($1,'check_accounts_health','failed','{}',3,2) RETURNING id""", owner,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        try:
            async with TestClient(TestServer(app)) as client:
                async with pool.acquire() as hold, hold.transaction():
                    await hold.fetchval("SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", oid)
                    for path in (
                        f"/api/miniapp/operation/{oid}/retry",
                        f"/api/miniapp/operation/{oid}/clone",
                        "/api/miniapp/operations/retry_failed",
                    ):
                        response = await asyncio.wait_for(client.post(
                            path, json={}, headers={"Authorization": "Bearer " + make_token(owner, secret)},
                        ), timeout=2)
                        async with response:
                            body = await response.text()
                            assert response.status == 503, (path, body)
                            assert "Повтор не запущен" in body
                    outcome = await asyncio.wait_for(operation_bus.resubmit_one(pool, owner, oid), timeout=2)
                    assert not outcome["ok"] and outcome["code"] == 503
                    assert await pool.fetchval(
                        "SELECT count(*) FROM operation_queue WHERE owner_id=$1", owner,
                    ) == 1
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)


@pytest.mark.asyncio
async def test_pending_receipts_never_fill_bulk_candidate_slots(monkeypatch):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN", "")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    from services import mini_app_api, mini_app_operations, operation_bus
    from services.mini_app_auth import make_token

    owner, secret = 9724463, "local-pending-bulk"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    accepted = []

    async def record_only(_pool, uid, op_type, params, **kwargs):
        assert (uid, op_type) == (owner, "check_accounts_health")
        accepted.append(params["retry_of_op"])
        return params["retry_of_op"]

    monkeypatch.setattr(operation_bus, "submit", record_only)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        older = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,created_at)
               VALUES($1,'check_accounts_health','failed','{}',3,1,now()-interval '2 minutes') RETURNING id""", owner,
        )
        await pool.execute(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,dead_letter_receipt_due_at)
               SELECT $1,'check_accounts_health','failed','{}',3,1,now()
               FROM generate_series(1, 31)""", owner,
        )
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        try:
            async with TestClient(TestServer(app)) as client:
                async with client.post(
                    "/api/miniapp/operations/retry_failed", headers={"Authorization": "Bearer " + make_token(owner, secret)},
                ) as response:
                    assert response.status == 200, await response.text()
                    assert (await response.json())["retried"] == 1
            assert accepted == [older]
            accepted.clear()
            assert (await operation_bus.resubmit_unfinished(pool, owner, limit=1))["retried"] == 1
            assert accepted == [older]
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1 AND id=$2", owner, older)
            denied = await operation_bus.resubmit_unfinished(pool, owner, limit=1)
            assert denied["receipt_pending"] and not denied["retried"]
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["candidate", "source"])
async def test_bulk_read_failure_is_not_reported_as_empty(monkeypatch, fault):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN", "")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    from services import mini_app_api, mini_app_operations, operation_bus
    from services.mini_app_auth import make_token

    owner, secret = 9724464, "local-bulk-read-outage"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)

    async def never_submit(*_args, **_kwargs):
        raise AssertionError("enumeration did not finish; nothing should be submitted")

    monkeypatch.setattr(operation_bus, "submit", never_submit)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        await pool.execute(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items)
               VALUES ($1,'check_accounts_health','failed','{}',3,1)""", owner,
        )

        class FaultyReads:
            async def fetch(self, sql, *args):
                if ((fault == "candidate" and "LIMIT 300" in sql)
                        or (fault == "source" and "id = ANY" in sql)):
                    raise RuntimeError("synthetic bulk read fault")
                return await pool.fetch(sql, *args)

            def __getattr__(self, name):
                return getattr(pool, name)

        app = web.Application()
        mini_app_operations.setup_routes(app, FaultyReads())
        try:
            async with TestClient(TestServer(app)) as client:
                async with client.post(
                    "/api/miniapp/operations/retry_failed",
                    headers={"Authorization": "Bearer " + make_token(owner, secret)},
                ) as response:
                    body = await response.text()
                    assert response.status == 503, body
                    assert "Повтор не запущен" in body
                    assert "synthetic bulk read fault" not in body
            assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", owner) == 1
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE owner_id=$1", owner)


@pytest.mark.asyncio
async def test_startup_guard_rejects_disabled_admission_trigger():
    dsn = os.environ.get("INFRAGRAM_TEST_DSN", "")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    from database.db import SchemaMigrationError, verify_dead_letter_receipt_guard

    conn = await asyncpg.connect(dsn)
    tx = conn.transaction()
    await tx.start()
    try:
        await verify_dead_letter_receipt_guard(conn)
        await conn.execute(
            "ALTER TABLE operation_queue DISABLE TRIGGER trg_guard_operation_dead_letter_receipt",
        )
        with pytest.raises(SchemaMigrationError, match="schema_v426"):
            await verify_dead_letter_receipt_guard(conn)
    finally:
        await tx.rollback()
        await conn.close()


@pytest.mark.asyncio
async def test_create_pool_does_not_accept_recorded_but_incomplete_schema(monkeypatch, migrated_local_dsn):  # noqa: F811 (pytest fixture)
    # This test needs a prior recorded migration, not just the session
    # fixture's raw SQL baseline whose contents depend on shard ordering.
    dsn = migrated_local_dsn
    from database import db

    # db.create_pool() ходит в собственный DATABASE_URL (в тестах — заглушка
    # «postgres://test»), а проверять надо ровно ту мигрированную базу, где
    # лежит журнал и триггер. Указываем ему на тот же loopback-DSN.
    monkeypatch.setattr(db, "DATABASE_URL", dsn)
    monkeypatch.delenv("SCHEMA_STRICT", raising=False)
    # create_pool() берёт config.DATABASE_URL (импорт при загрузке модуля).
    # Без подмены на loopback-DSN теста он лезет в env/дефолт и падает
    # gaierror в CI (Name or service not known), а не проверяет схему.
    monkeypatch.setattr(db, "DATABASE_URL", dsn)
    created = []
    original = asyncpg.create_pool

    async def record_pool(*args, **kwargs):
        pool = await original(*args, **kwargs)
        created.append(pool)
        return pool

    monkeypatch.setattr(asyncpg, "create_pool", record_pool)
    conn = await asyncpg.connect(dsn)
    try:
        assert await conn.fetchval(
            "SELECT status='ok' FROM schema_migrations WHERE filename='schema_v426_dead_letter_receipt.sql'",
        )
        await conn.execute(
            "ALTER TABLE operation_queue DISABLE TRIGGER trg_guard_operation_dead_letter_receipt",
        )
        with pytest.raises(db.SchemaMigrationError, match="schema_v426"):
            await db.create_pool()
        assert len(created) == 1 and created[0].is_closing()
    finally:
        for pool in created:
            if not pool.is_closing():
                pool.terminate()
        await conn.execute(
            "ALTER TABLE operation_queue ENABLE TRIGGER trg_guard_operation_dead_letter_receipt",
        )
        await conn.close()
