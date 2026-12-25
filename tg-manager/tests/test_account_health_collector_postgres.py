"""Scheduled collector baseline, cache provenance, and restriction control.

Disposable PostgreSQL only. Every Telegram/checker and lease edge is synthetic.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import account_health

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not DSN, reason="disposable synthetic PostgreSQL required")]
A, B, C = 430100, 430200, 430300


@asynccontextmanager
async def rows_rolled_back(conn):
    tx = conn.transaction()
    await tx.start()
    try:
        yield
    finally:
        await tx.rollback()


async def insert_account(conn, owner, suffix, *, active=True, status="active"):
    return await conn.fetchval("""
        INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,trust_score,added_at)
        VALUES($1,$2,'synthetic-stub',$3,$4,0.55,NOW()-INTERVAL '12 days') RETURNING id
    """, owner, f"+10000{owner}{suffix:02}", active, status)


async def one_tick(pool, monkeypatch):
    waits, checks = [], []
    ticks = iter((1000.0, 1000.25))

    async def stop(delay):
        waits.append(delay)
        raise asyncio.CancelledError()

    async def no_external_check(synthetic_pool):
        checks.append(synthetic_pool)

    monkeypatch.setattr(account_health, "asyncio",
                        SimpleNamespace(sleep=stop, CancelledError=asyncio.CancelledError))
    monkeypatch.setattr(account_health, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(account_health, "_run_spambot_check_cycle", no_external_check)
    started = perf_counter()
    with pytest.raises(asyncio.CancelledError):
        await account_health.run_health_check_loop(pool, interval_s=3600)
    return waits, checks, (perf_counter() - started) * 1000


async def test_scheduled_write_only_uses_same_run_same_owner_active_input(monkeypatch):
    import asyncpg

    conn = await asyncpg.connect(DSN, command_timeout=10)
    try:
        async with rows_rolled_back(conn):
            healthy = await insert_account(conn, A, 1)
            restricted = await insert_account(conn, B, 2, status="spamblock")
            inactive = await insert_account(conn, A, 3, active=False)
            transferred = await insert_account(conn, A, 4)
            await conn.executemany("INSERT INTO account_flood_log(account_id) VALUES($1)",
                                   [(restricted,), (restricted,)])
            await conn.execute("""
                INSERT INTO operation_audit(owner_id,account_id,action,result)
                VALUES($1,$2,'synthetic','success'),($1,$2,'synthetic','error')
            """, B, restricted)

            monkeypatch.setattr(account_health, "_health_cache", {})
            account_health.get_health(inactive).health_score = 3.5

            class LateTransfer:
                def __init__(self):
                    self.all_calls = []

                async def fetch(self, sql, *args):
                    self.all_calls.append(sql)
                    return await conn.fetch(sql, *args)

                async def fetchval(self, sql, *args):
                    self.all_calls.append(sql)
                    return await conn.fetchval(sql, *args)

                async def execute(self, sql, *args):
                    self.all_calls.append(sql)
                    if "INSERT INTO account_health_history" in sql:
                        # After health refresh and owner lookup, before the write.
                        await conn.execute("UPDATE tg_accounts SET owner_id=$1 WHERE id=$2",
                                           C, transferred)
                    return await conn.execute(sql, *args)

            pool = LateTransfer()
            waits, checks, elapsed = await one_tick(pool, monkeypatch)
            rows = await conn.fetch("""
                SELECT account_id,owner_id,suitability,flood_events_7d,success_ops,fail_ops
                FROM account_health_history WHERE owner_id=ANY($1::bigint[])
            """, [A, B, C])
            print(f"collector fixture: {len(pool.all_calls)} SQL calls, {len(rows)} snapshots, {elapsed:.2f} ms")
            assert waits == [3599.75] and checks == [pool]
            assert sum("INSERT INTO account_health_history" in q for q in pool.all_calls) == 1
            assert {(r["account_id"], r["owner_id"]) for r in rows} == {(healthy, A), (restricted, B)}
            held = next(r for r in rows if r["account_id"] == restricted)
            flags = json.loads(held["suitability"])
            assert not flags["dm"] and not flags["invite"]
            assert (held["flood_events_7d"], held["success_ops"], held["fail_ops"]) == (2, 1, 1)
    finally:
        await conn.close()


async def test_scheduled_missing_inputs_create_no_snapshot_not_even_cached(monkeypatch):
    import asyncpg

    conn = await asyncpg.connect(DSN, command_timeout=10)
    try:
        async with rows_rolled_back(conn):
            missing = await insert_account(conn, A, 7)
            monkeypatch.setattr(account_health, "_health_cache", {})
            account_health.get_health(missing).health_score = 99

            class EmptyRefresh:
                async def fetch(self, sql, *args):
                    if "has_active_warmup" in sql:
                        return []  # owner was listed first; cohort changed before refresh
                    return await conn.fetch(sql, *args)

                async def fetchval(self, sql, *args):
                    return await conn.fetchval(sql, *args)

                async def execute(self, sql, *args):
                    return await conn.execute(sql, *args)

            waits, checks, _ = await one_tick(EmptyRefresh(), monkeypatch)
            assert waits == [3599.75] and len(checks) == 1
            assert await conn.fetchval("SELECT count(*) FROM account_health_history WHERE owner_id=$1", A) == 0
    finally:
        await conn.close()


async def test_unverified_restriction_probe_preserves_old_hold_and_lease_denial_does_not_probe(monkeypatch):
    import asyncpg
    from services import op_worker

    conn = await asyncpg.connect(DSN, command_timeout=10)
    try:
        async with rows_rolled_back(conn):
            acc_id = await insert_account(conn, A, 9, status="spamblock")
            acc = {"id": acc_id, "owner_id": A, "session_str": "synthetic-stub"}
            probe = AsyncMock(return_value={"status": "active", "restriction_checked": False})
            lease = AsyncMock(side_effect=[False, True])
            release = AsyncMock()
            monkeypatch.setattr(op_worker, "try_claim_account", lease)
            monkeypatch.setattr(op_worker, "release_accounts", release)
            await account_health._spambot_check_one(conn, acc, probe)
            probe.assert_not_awaited()
            release.assert_not_awaited()
            await account_health._spambot_check_one(conn, acc, probe)
            probe.assert_awaited_once()
            release.assert_awaited_once_with([acc_id])
            saved = await conn.fetchrow("""
                SELECT acc_status, last_real_check_at,
                       now()-last_spambot_check_at > INTERVAL '17 hours' AS deferred
                FROM tg_accounts WHERE id=$1
            """, acc_id)
            assert saved["acc_status"] == "spamblock" and saved["last_real_check_at"] is None
            assert saved["deferred"] is True
    finally:
        await conn.close()

async def test_collector_preserves_explicit_zero_trust_in_score_and_state(monkeypatch):
    import asyncpg

    conn = await asyncpg.connect(DSN, command_timeout=10)
    try:
        async with rows_rolled_back(conn):
            zero, neutral, full = [await insert_account(conn, A, i) for i in range(81, 84)]
            other_owner_row = await insert_account(conn, 430419, 84)
            await conn.executemany(
                "UPDATE tg_accounts SET trust_score=$1, added_at=NOW()-INTERVAL '33 days' WHERE id=$2",
                [(0.0, zero), (0.35, neutral), (1.0, full)],
            )
            for account in (zero, neutral, full):
                await conn.execute("""
                    INSERT INTO operation_audit(owner_id,account_id,action,result)
                    SELECT $1,$2,'synthetic','success' FROM generate_series(1,100)
                """, A, account)
            monkeypatch.setattr(account_health, "_health_cache", {})
            await one_tick(conn, monkeypatch)
            expected = {
                zero: (0.0, 80.0, "raw"),
                neutral: (0.35, 90.5, "ready"),
                full: (1.0, 100.0, "veteran"),
            }
            saved = await conn.fetch("""
                SELECT account_id, trust_score, health_score, warmup_state
                FROM account_health_history WHERE owner_id=$1
            """, A)
            assert {r["account_id"]: (float(r["trust_score"]), float(r["health_score"]),
                                     r["warmup_state"]) for r in saved} == expected
            # Сборщик обходит ВСЕ аккаунты базы: строки, оставленные другими
            # тестами той же части CI, тоже попадают в кэш. Сверяем только свои,
            # а строку другого владельца — только на присутствие.
            assert other_owner_row in account_health._health_cache
            assert {ident: (item.health_score, item.warmup_state.value)
                    for ident, item in account_health._health_cache.items()
                    if ident in expected} == {
                        ident: (score, state) for ident, (_, score, state) in expected.items()
                    }
    finally:
        await conn.close()
