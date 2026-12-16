from __future__ import annotations

import asyncio
import logging

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401
from database import startup_repairs as repairs


async def _ensure(pool):
    old = (
        "ALTER TABLE subscriptions DROP CONSTRAINT IF EXISTS subscriptions_plan_check",
        "ALTER TABLE subscriptions ADD CONSTRAINT subscriptions_plan_check "
        "CHECK (plan = ANY (ARRAY['free', 'paid', 'starter', 'pro', 'enterprise']))",
    )
    helper = getattr(repairs, "repair_subscription_plan_constraint", None)
    if helper is None:
        await repairs.apply_startup_repairs(pool, old, logging.getLogger("test"))
    else:
        await helper(pool, logging.getLogger("test"))


async def _constraint(pool):
    return await pool.fetchrow(
        """SELECT oid, convalidated, pg_get_constraintdef(oid, false) AS definition
             FROM pg_catalog.pg_constraint
            WHERE conrelid=pg_catalog.to_regclass('subscriptions') AND conname='subscriptions_plan_check'"""
    )


@pytest.mark.asyncio
async def test_valid_plan_check_keeps_oid_and_does_not_wait_on_unrelated_billing_read(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        before = await _constraint(pool)
        print("plan definition:", before["definition"])
        async with pool.acquire() as conn, conn.transaction():
            await conn.fetchval("SELECT count(*) FROM subscriptions")
            task = asyncio.create_task(_ensure(pool))
            await asyncio.wait({task}, timeout=0.75)
            completed_before_reader = task.done()
        await asyncio.wait_for(task, 3)
        assert completed_before_reader
        assert await _constraint(pool) == before


@pytest.mark.asyncio
async def test_failed_replacement_leaves_previous_check_intact(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        await pool.execute(
            """ALTER TABLE subscriptions DROP CONSTRAINT subscriptions_plan_check,
                 ADD CONSTRAINT subscriptions_plan_check CHECK (plan IN ('free','old_fixture'))"""
        )
        await pool.execute(
            "INSERT INTO subscriptions(user_id, plan, expires_at) VALUES (601,'old_fixture', now()+interval '1 day')"
        )
        before = await _constraint(pool)
        await _ensure(pool)
        assert await _constraint(pool) == before  # do not remove or replace existing legacy protection
        with pytest.raises(asyncpg.CheckViolationError):
            await pool.execute(
                "INSERT INTO subscriptions(user_id, plan, expires_at) VALUES (602,'other_bad', now()+interval '1 day')"
            )
        assert await pool.fetchval("SELECT plan FROM subscriptions WHERE user_id=601") == "old_fixture"


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", ["missing", "narrow", "not_valid"])
async def test_legacy_repair_installs_and_revalidates_plan_check(migrated_local_dsn, legacy):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        await pool.execute("ALTER TABLE subscriptions DROP CONSTRAINT subscriptions_plan_check")
        if legacy == "narrow":
            await pool.execute(
                "ALTER TABLE subscriptions ADD CONSTRAINT subscriptions_plan_check CHECK (plan IN ('free','starter'))"
            )
        elif legacy == "not_valid":
            await pool.execute(
                """ALTER TABLE subscriptions ADD CONSTRAINT subscriptions_plan_check
                   CHECK (plan = ANY (ARRAY['free', 'paid', 'starter', 'pro', 'enterprise'])) NOT VALID"""
            )
        await _ensure(pool)
        assert (await _constraint(pool))["convalidated"]
        await pool.execute(
            "INSERT INTO subscriptions(user_id, plan, expires_at) VALUES (601,'paid', now()+interval '1 day')"
        )
        with pytest.raises(asyncpg.CheckViolationError):
            await pool.execute(
                "INSERT INTO subscriptions(user_id, plan, expires_at) VALUES (602,'other_bad', now()+interval '1 day')"
            )


@pytest.mark.asyncio
async def test_legacy_catalog_repair_defers_while_read_lock_is_held_and_can_later_finish(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        await pool.execute(
            """ALTER TABLE subscriptions DROP CONSTRAINT subscriptions_plan_check,
                 ADD CONSTRAINT subscriptions_plan_check CHECK (plan IN ('free','starter'))"""
        )
        before = await _constraint(pool)
        async with pool.acquire() as reader, reader.transaction():
            await reader.fetchval("SELECT count(*) FROM subscriptions")
            await asyncio.wait_for(_ensure(pool), timeout=4)
            assert await _constraint(reader) == before
        await asyncio.gather(_ensure(pool), _ensure(pool))
        changed = await _constraint(pool)
        assert changed["oid"] != before["oid"]
        assert changed["convalidated"] and "'paid'" in changed["definition"]
        await _ensure(pool)
        assert await _constraint(pool) == changed
