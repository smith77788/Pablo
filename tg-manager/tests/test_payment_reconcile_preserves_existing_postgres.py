"""DR reconciliation must neither downgrade nor reactivate an existing subscription."""
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from services import payment_recovery


@pytest.mark.asyncio
@pytest.mark.parametrize("existing_active,fault", [
    (True, None), (False, None), (True, "mirror"), (True, "race"),
])
async def test_recovery_only_recreates_missing_subscriptions(monkeypatch, existing_active, fault):
    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    source = urlsplit(dsn)
    if source.hostname != "127.0.0.1":
        pytest.skip("disposable loopback PostgreSQL required")
    monkeypatch.delenv("CRYPTOPAY_TOKEN", raising=False)
    db_name = "fixture_billing_restore_" + uuid4().hex
    now = datetime.now(timezone.utc)
    expiry = now + timedelta(days=80)
    start = now - timedelta(days=1)
    payment_date = now - timedelta(days=5)

    class SyntheticProvider:
        async def get_star_transactions(self, **_):
            return SimpleNamespace(transactions=[
                SimpleNamespace(id=f"fixture-{uid}", date=payment_date,
                                source=SimpleNamespace(invoice_payload=f"{uid}:starter:1:test"))
                for uid in (1, 2)
            ])

    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f'CREATE DATABASE "{db_name}"')
        try:
            async with asyncpg.create_pool(source._replace(path="/"+db_name).geturl()) as pool:
                await pool.execute("""
                    CREATE TABLE subscriptions(user_id bigint primary key, plan text, expires_at timestamptz,
                                                is_active boolean, started_at timestamptz);
                    CREATE TABLE platform_users(user_id bigint primary key, current_plan text, plan_expires_at timestamptz);
                """)
                await pool.execute("INSERT INTO subscriptions VALUES(1,'enterprise',$1,$2,$3)", expiry, existing_active, start)
                await pool.execute("INSERT INTO platform_users VALUES(1,'enterprise',$1),(2,'free',NULL)", expiry)
                pool_query = """
                    SELECT s.user_id, s.plan,s.expires_at,s.is_active,s.started_at,
                           p.current_plan,p.plan_expires_at
                    FROM subscriptions s JOIN platform_users p USING(user_id) ORDER BY user_id
                """
                before = await pool.fetch(pool_query)
                dry = await payment_recovery.reconcile(pool, SyntheticProvider(), None)
                assert await pool.fetch(pool_query) == before
                presented_pool = pool
                if fault == "mirror":
                    await pool.execute("""
                        ALTER TABLE platform_users ADD CONSTRAINT no_test_starter CHECK (current_plan <> 'starter')
                    """)
                if fault == "race":
                    from contextlib import asynccontextmanager

                    class DelayedSnapshot:
                        done = False
                        def __init__(self, conn):
                            self.conn = conn
                        def __getattr__(self, name):
                            return getattr(self.conn, name)
                        async def fetch(self, sql, *args):
                            items = await self.conn.fetch(sql, *args)
                            if not self.done and "ANY" in sql:
                                self.done = True
                                async with pool.acquire() as other:
                                    async with other.transaction():
                                        await other.execute("INSERT INTO subscriptions VALUES(2,'pro',$1,true,$2)", expiry, start)
                                        await other.execute("UPDATE platform_users SET current_plan='pro',plan_expires_at=$1 WHERE user_id=2", expiry)
                            return items

                    class RacePool:
                        @asynccontextmanager
                        async def acquire(self):
                            async with pool.acquire() as conn:
                                yield DelayedSnapshot(conn)
                    presented_pool = RacePool()
                report = await payment_recovery.reconcile(presented_pool, SyntheticProvider(), None, dry_run=False)
                rows = await pool.fetch(pool_query)
                assert rows[0] == before[0]
                assert dry["eligible"] == report["eligible"] == 1
                if fault == "mirror":
                    assert len(rows) == 1
                    assert report["applied"] == 0 and report["failed"] == 1
                    return
                if fault == "race":
                    assert rows[1]["plan"] == rows[1]["current_plan"] == "pro"
                    assert rows[1]["expires_at"] == rows[1]["plan_expires_at"] == expiry
                    assert report["applied"] == 0 and report["preserved"] == 2
                    return
                assert rows[1]["plan"] == rows[1]["current_plan"] == "starter"
                assert rows[1]["expires_at"] == rows[1]["plan_expires_at"] == payment_date+timedelta(days=30)
                assert report["applied"] == report["preserved"] == 1
                retry = await payment_recovery.reconcile(pool, SyntheticProvider(), None, dry_run=False)
                assert retry["applied"] == 0 and retry["preserved"] == 2
                assert await pool.fetch(pool_query) == rows
        finally:
            await admin.execute(f'DROP DATABASE "{db_name}"')
    finally:
        await admin.close()
