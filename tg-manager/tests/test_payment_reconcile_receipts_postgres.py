"""Replay of provider receipt records is not another confirmed purchase."""
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest

from services import payment_recovery as recovery


@pytest.mark.asyncio
async def test_recovery_counts_unique_receipts_and_holds_ambiguous_owners(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    source = urlsplit(dsn)
    if source.hostname != "127.0.0.1":
        pytest.skip("disposable loopback PostgreSQL required")
    db_name = "fixture_billing_receipts_" + uuid4().hex
    paid = datetime.now(timezone.utc) - timedelta(days=2)

    def star(uid, ref, plan="starter"):
        return NS(id=ref, date=paid, source=NS(invoice_payload=f"{uid}:{plan}:1:fixture"))

    class SyntheticStars:
        async def get_star_transactions(self, **_):
            return NS(transactions=[
                star(1, "shared-ns"), star(1, "shared-ns"),
                star(2, "collision"), star(3, "collision", "pro"),
                star(3, "otherwise-ok"), star(4, None),
                star(5, "legit-a"), star(5, "legit-b"),
            ])

    async def synthetic_cryptopay(_http, _token):
        return [recovery.Payment(1, "starter", 1, paid, "cryptopay", "shared-ns")]

    monkeypatch.setattr(recovery, "fetch_cryptopay", synthetic_cryptopay)
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f'CREATE DATABASE "{db_name}"')
        try:
            async with asyncpg.create_pool(source._replace(path="/"+db_name).geturl()) as pool:
                await pool.execute("""
                    CREATE TABLE subscriptions(user_id bigint primary key, plan text, expires_at timestamptz,
                                                is_active boolean, started_at timestamptz);
                    CREATE TABLE platform_users(user_id bigint primary key, current_plan text, plan_expires_at timestamptz);
                    INSERT INTO platform_users SELECT id,'free',NULL FROM generate_series(1,5) AS id;
                """)
                preview = await recovery.reconcile(pool, SyntheticStars(), None)
                assert await pool.fetchval("SELECT count(*) FROM subscriptions") == 0
                applied = await recovery.reconcile(pool, SyntheticStars(), None, dry_run=False)
                rows = await pool.fetch("SELECT user_id,expires_at FROM subscriptions ORDER BY user_id")
                assert [dict(row) for row in rows] == [
                    {"user_id": uid, "expires_at": paid + timedelta(days=60)} for uid in (1, 5)
                ]
                assert applied["applied"] == preview["eligible"] == 2
                assert applied["receipt_duplicates"] == preview["receipt_duplicates"] == 1
                assert applied["receipt_review"] == preview["receipt_review"] == 3
                retry = await recovery.reconcile(pool, SyntheticStars(), None, dry_run=False)
                assert retry["applied"] == 0
                assert retry["preserved"] == 2
                assert rows == await pool.fetch("SELECT user_id,expires_at FROM subscriptions ORDER BY user_id")
        finally:
            await admin.execute(f'DROP DATABASE "{db_name}"')
    finally:
        await admin.close()
