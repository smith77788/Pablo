"""Health history uses immutable observations, never a later cache or trust value."""
from __future__ import annotations

import json
import os
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import account_health


@pytest.mark.asyncio
async def test_observed_history_keeps_read_values_and_fences_live_account(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("isolated migrated PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    owner, foreign = 25266571, 25266572
    conn = await asyncpg.connect(dsn)
    try:
        tx = conn.transaction()
        await tx.start()
        try:
            monkeypatch.setattr(account_health, "_health_cache", {})
            aids = {}
            for case, oid, trust in [("cached", owner, 0.0), ("lease", owner, 0.625),
                                     ("transfer", owner, 0.625), ("disabled", owner, 0.625),
                                     ("toggle", owner, 0.625), ("trust", owner, 0.625),
                                     ("status", owner, 0.625), ("foreign", foreign, 0.625)]:
                aids[case] = await conn.fetchval("""
                    INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,trust_score,added_at)
                    VALUES($1,$2,'synthetic',TRUE,'active',$3,now()-interval '12 days') RETURNING id
                """, oid, "health-immutable-" + case, trust)
            cached = account_health.get_health(aids["cached"])
            cached.suitability["dm"] = False
            cohort = {}
            await account_health.load_from_db(conn, owner, snapshot_cohort=cohort)
            await account_health.load_from_db(conn, foreign, snapshot_cohort=cohort)
            expected_score = cached.health_score
            # Another task can mutate or evict the live in-memory entry.
            cached.health_score = 1
            cached.suitability["dm"] = True
            account_health._health_cache.clear()

            await conn.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2", foreign, aids["transfer"])
            await conn.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=ANY($1::int[])", [aids["disabled"], aids["toggle"]])
            await conn.execute("UPDATE tg_accounts SET is_active=TRUE WHERE id=$1", aids["toggle"])
            await conn.execute("UPDATE tg_accounts SET trust_score=0.75 WHERE id=$1", aids["trust"])
            await conn.execute("UPDATE tg_accounts SET acc_status='frozen' WHERE id=$1", aids["status"])
            await conn.execute("""
                UPDATE tg_accounts SET in_operation=TRUE,op_lease_owner='synthetic',
                                       op_lease_until=now()+interval '1 minute' WHERE id=$1
            """, aids["lease"])

            class Writer:
                def __init__(self):
                    self.calls = 0

                async def execute(self, sql, *args):
                    self.calls += 1
                    return await conn.execute(sql, *args)

            writer = Writer()
            assert await account_health._persist_health_snapshots(writer, owner, snapshot_cohort=cohort) == 2
            assert writer.calls == 1
            rows = await conn.fetch("""
                SELECT account_id,owner_id,health_score,trust_score,suitability
                FROM account_health_history WHERE account_id=ANY($1::int[])
            """, list(aids.values()))
            assert {r["account_id"] for r in rows} == {aids["cached"], aids["lease"]}
            assert {r["owner_id"] for r in rows} == {owner}
            observed = next(row for row in rows if row["account_id"] == aids["cached"])
            assert float(observed["health_score"]) == round(expected_score, 2)
            assert float(observed["trust_score"]) == 0
            assert json.loads(observed["suitability"])["dm"] is False
            lease = next(row for row in rows if row["account_id"] == aids["lease"])
            assert float(lease["trust_score"]) == 0.625
            assert await account_health._persist_health_snapshots(writer, owner, snapshot_cohort={}) == 0
            assert writer.calls == 1
        finally:
            await tx.rollback()
    finally:
        await conn.close()
