"""Daily provisional claims through PostgreSQL and synthetic commit acknowledgments.

No Telegram client is constructed. Each test uses a disposable schema on
INFRAGRAM_TEST_DSN, including the actual row lock and lease timestamps.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import asyncpg
import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")

OWNER = 21_371
ACCOUNT = 431
PEER = "test-foreign-worker-classified"


@asynccontextmanager
async def _stand(monkeypatch):
    from services import op_worker as worker

    schema = f"daily_ticket_{uuid4().hex}"
    control = await asyncpg.connect(DSN)
    try:
        await control.execute(f"CREATE SCHEMA {schema}")
        async with asyncpg.create_pool(
            DSN,
            min_size=2,
            max_size=5,
            server_settings={"search_path": schema},
        ) as pool:
            await pool.execute(
                """CREATE TABLE tg_accounts (
                    id integer PRIMARY KEY,
                    owner_id bigint NOT NULL,
                    session_str text DEFAULT 'test-only',
                    is_active boolean NOT NULL DEFAULT TRUE,
                    in_operation boolean NOT NULL DEFAULT FALSE,
                    op_lease_owner text,
                    op_lease_until timestamptz
                )"""
            )
            await pool.execute(
                "INSERT INTO tg_accounts(id,owner_id) VALUES($1,$2)", ACCOUNT, OWNER
            )
            monkeypatch.setattr(worker, "_accounts_lock", asyncio.Lock())
            monkeypatch.setattr(worker, "_accounts_in_use", set())
            monkeypatch.setattr(worker, "_daily_provisional_leases", {})
            monkeypatch.setattr(worker, "_daily_lease_snapshot_gate", asyncio.Lock())
            monkeypatch.setattr(worker, "_daily_releases_in_flight", {})
            monkeypatch.setattr(worker, "_daily_uncertain_releases", set())
            monkeypatch.setattr(worker, "_daily_uncertain_release_overflow", False)
            monkeypatch.setattr(worker, "_operation_account_locks", {})
            monkeypatch.setattr(worker, "_op_shares", {})
            monkeypatch.setattr(worker, "_shutting_down", False)
            monkeypatch.setattr(worker, "_db_pool", pool)
            yield worker, pool
    finally:
        await control.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await control.close()


async def _lease(pool):
    row = await pool.fetchrow(
        "SELECT in_operation,op_lease_owner,op_lease_until "
        "FROM tg_accounts WHERE id=$1",
        ACCOUNT,
    )
    return tuple(row)


async def _expire(pool):
    # Simulate the original TTL elapsing without modifying production settings.
    await pool.execute(
        "UPDATE tg_accounts SET op_lease_until=now()-interval '1 second' WHERE id=$1",
        ACCOUNT,
    )


async def _until_reaped(worker):
    async with asyncio.timeout(3):
        while await worker.accounts_busy_now([ACCOUNT]):
            await worker.renew_leases()
            await asyncio.sleep(0.01)


class _DelayedClaimPool:
    """Delay precisely the first acquired transaction's exit."""

    def __init__(self, pool, *, lose_ack=False, before_commit=False):
        self.pool = pool
        self.lose_ack = lose_ack
        self.before_commit = before_commit
        self.entered = asyncio.Event()
        self.resume = asyncio.Event()
        self.completed = asyncio.Event()
        self.first = True

    def __getattr__(self, name):
        return getattr(self.pool, name)

    @asynccontextmanager
    async def acquire(self, *args, **kwargs):
        intercept, self.first = self.first, False
        async with self.pool.acquire(*args, **kwargs) as conn:
            if not intercept:
                yield conn
                return

            gate = self

            class ClaimConnection:
                def __getattr__(self, name):
                    return getattr(conn, name)

                @asynccontextmanager
                async def transaction(self, *args, **kwargs):
                    if gate.before_commit:
                        async with conn.transaction(*args, **kwargs):
                            gate.entered.set()
                            await gate.resume.wait()
                            yield
                        return
                    async with conn.transaction(*args, **kwargs):
                        yield
                    gate.entered.set()
                    await gate.resume.wait()
                    if gate.lose_ack:
                        raise ConnectionError("synthetic loss of the commit reply")

            try:
                yield ClaimConnection()
            finally:
                self.completed.set()


def test_owner_fenced_daily_claim_keeps_foreign_leases_and_can_promote(monkeypatch):
    async def run():
        async with _stand(monkeypatch) as (worker, pool):
            assert not await worker.try_claim_daily_background(OWNER + 1, ACCOUNT)
            assert not await worker.accounts_busy_now([ACCOUNT])
            assert await _lease(pool) == (False, None, None)

            await pool.execute(
                "UPDATE tg_accounts SET in_operation=TRUE,op_lease_owner=$2,"
                "op_lease_until=now()+interval '10 minutes' WHERE id=$1",
                ACCOUNT,
                PEER,
            )
            foreign = await _lease(pool)
            assert not await worker.try_claim_daily_background(OWNER, ACCOUNT)
            assert await _lease(pool) == foreign
            assert not await worker.accounts_busy_now([ACCOUNT])

            await _expire(pool)
            assert await worker.try_claim_daily_background(OWNER, ACCOUNT)
            granted = await _lease(pool)
            assert granted[:2] == (True, worker._WORKER_ID)
            assert await worker.accounts_busy_now([ACCOUNT]) == {ACCOUNT}
            assert await worker.renew_leases() == 1
            assert (await _lease(pool))[2] >= granted[2]
            await worker.release_accounts([ACCOUNT])
            assert await _lease(pool) == (False, None, None)

    asyncio.run(run())


def test_cancelled_known_denial_reaps_without_releasing_foreign_lease(monkeypatch):
    async def run():
        async with _stand(monkeypatch) as (worker, pool):
            await pool.execute(
                "UPDATE tg_accounts SET in_operation=TRUE,op_lease_owner=$2,"
                "op_lease_until=now()+interval '10 minutes' WHERE id=$1",
                ACCOUNT,
                PEER,
            )
            foreign = await _lease(pool)
            gate = _DelayedClaimPool(pool, before_commit=True)
            monkeypatch.setattr(worker, "_db_pool", gate)
            claim = asyncio.create_task(
                worker.try_claim_daily_background(OWNER, ACCOUNT)
            )
            try:
                await asyncio.wait_for(gate.entered.wait(), 3)
                assert await worker.accounts_busy_now([ACCOUNT]) == {ACCOUNT}
                claim.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(claim, 3)
                assert await worker.renew_leases() == 0
                assert await worker.accounts_busy_now([ACCOUNT]) == {ACCOUNT}
                await worker.release_accounts([ACCOUNT])  # delayed cleanup is not proof
                assert await worker.accounts_busy_now([ACCOUNT]) == {ACCOUNT}
                assert await _lease(pool) == foreign
            finally:
                gate.resume.set()
                if not claim.done():
                    claim.cancel()
                    await asyncio.gather(claim, return_exceptions=True)
            await asyncio.wait_for(gate.completed.wait(), 3)
            await _until_reaped(worker)
            assert await _lease(pool) == foreign

    asyncio.run(run())


@pytest.mark.parametrize(
    "lose_ack", [False, True], ids=["confirmed", "commit-reply-lost"]
)
def test_cancelled_grant_is_not_renewed_or_released_before_authoritative_expiry(
    monkeypatch, lose_ack
):
    async def run():
        async with _stand(monkeypatch) as (worker, pool):
            gate = _DelayedClaimPool(pool, lose_ack=lose_ack)
            monkeypatch.setattr(worker, "_db_pool", gate)
            claim = asyncio.create_task(
                worker.try_claim_daily_background(OWNER, ACCOUNT)
            )
            try:
                await asyncio.wait_for(gate.entered.wait(), 3)
                granted = await _lease(pool)
                assert granted[:2] == (True, worker._WORKER_ID)
                claim.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(claim, 3)
            finally:
                gate.resume.set()
                if not claim.done():
                    claim.cancel()
                    await asyncio.gather(claim, return_exceptions=True)

            await asyncio.wait_for(gate.completed.wait(), 3)
            assert await worker.renew_leases() == 0
            assert await worker.accounts_busy_now([ACCOUNT]) == {ACCOUNT}
            await worker.release_accounts([ACCOUNT])
            await worker._reconcile_in_operation(pool)
            assert await _lease(pool) == granted
            assert not await worker.try_claim_daily_background(OWNER, ACCOUNT)
            assert not await worker.try_claim_accounts([ACCOUNT])

            await _expire(pool)
            async with pool.acquire() as conn, conn.transaction():
                await conn.fetchval(
                    "SELECT id FROM tg_accounts WHERE id=$1 FOR UPDATE", ACCOUNT
                )
                assert await asyncio.wait_for(worker.renew_leases(), 3) == 0
                assert await worker.accounts_busy_now([ACCOUNT]) == {ACCOUNT}, (
                    "SKIP LOCKED is ambiguity, not permission to remove a ticket"
                )

            await _until_reaped(worker)
            expired = await _lease(pool)
            assert expired[:2] == (True, worker._WORKER_ID)
            assert expired[2] < granted[2], "reaping only removed the local ticket"

            assert await worker.try_claim_daily_background(OWNER, ACCOUNT)
            successor = await _lease(pool)
            assert successor[:2] == (True, worker._WORKER_ID)
            assert successor[2] > expired[2]
            assert await worker.renew_leases() == 1
            assert await worker.accounts_busy_now([ACCOUNT]) == {ACCOUNT}
            await worker.release_accounts([ACCOUNT])
            assert await _lease(pool) == (False, None, None)

    asyncio.run(run())


def test_lost_ack_never_promotes_and_reaping_keeps_peer_successor(monkeypatch):
    async def run():
        async with _stand(monkeypatch) as (worker, pool):
            gate = _DelayedClaimPool(pool, lose_ack=True)
            monkeypatch.setattr(worker, "_db_pool", gate)
            claim = asyncio.create_task(
                worker.try_claim_daily_background(OWNER, ACCOUNT)
            )
            try:
                await asyncio.wait_for(gate.entered.wait(), 3)
                assert (await _lease(pool))[:2] == (True, worker._WORKER_ID)
            finally:
                gate.resume.set()
            assert not await asyncio.wait_for(claim, 3), (
                "a real COMMIT without a received acknowledgment must not open a session"
            )
            assert await worker.accounts_busy_now([ACCOUNT]) == {ACCOUNT}
            await _expire(pool)
            # Another replica may legitimately take the account after expiry.
            changed = await pool.execute(
                "UPDATE tg_accounts SET op_lease_owner=$2,"
                "op_lease_until=now()+interval '10 minutes' "
                "WHERE id=$1 AND op_lease_until<now()",
                ACCOUNT,
                PEER,
            )
            assert changed == "UPDATE 1"
            peer = await _lease(pool)
            await _until_reaped(worker)
            assert not await worker.try_claim_daily_background(OWNER, ACCOUNT)
            await worker._reconcile_in_operation(pool)
            assert await _lease(pool) == peer

    asyncio.run(run())


class _DelayedLeaseUpdate:
    """Block a real lease-clearing statement after its local-state snapshot."""

    def __init__(self, pool):
        self.pool = pool
        self.update_entered = asyncio.Event()
        self.resume = asyncio.Event()
        self.claim_acquisitions = 0

    def __getattr__(self, name):
        return getattr(self.pool, name)

    def acquire(self, *args, **kwargs):
        self.claim_acquisitions += 1
        return self.pool.acquire(*args, **kwargs)

    async def execute(self, sql, *args, **kwargs):
        if "UPDATE tg_accounts" in sql and "op_lease_owner=null" in "".join(
            sql.lower().split()
        ):
            self.update_entered.set()
            await self.resume.wait()
        return await self.pool.execute(sql, *args, **kwargs)


@pytest.mark.parametrize("source", ["reconcile", "ordinary-release"])
def test_daily_claim_defers_during_a_lease_clear_already_in_flight(monkeypatch, source):
    async def run():
        async with _stand(monkeypatch) as (worker, pool):
            if source == "ordinary-release":
                assert await worker.try_claim_accounts([ACCOUNT]) == [ACCOUNT]
            previous = await _lease(pool)
            gate = _DelayedLeaseUpdate(pool)
            monkeypatch.setattr(worker, "_db_pool", gate)
            clear = asyncio.create_task(
                worker._reconcile_in_operation(gate)
                if source == "reconcile"
                else worker.release_accounts([ACCOUNT])
            )
            try:
                await asyncio.wait_for(gate.update_entered.wait(), 3)
                assert not await worker.accounts_busy_now([ACCOUNT]), (
                    "the old local snapshot can be empty even with a DB clear pending"
                )
                assert not await asyncio.wait_for(
                    worker.try_claim_daily_background(OWNER, ACCOUNT), 3
                )
                assert gate.claim_acquisitions == 0, (
                    "daily must defer by local exclusion, not queue a competing SQL grant"
                )
                assert await _lease(pool) == previous
            finally:
                gate.resume.set()
                await asyncio.wait_for(clear, 3)

            assert await _lease(pool) == (False, None, None)
            assert await worker.try_claim_daily_background(OWNER, ACCOUNT)
            assert (await _lease(pool))[:2] == (True, worker._WORKER_ID)
            await worker.release_accounts([ACCOUNT])

    asyncio.run(run())


def test_daily_claim_defers_while_a_heartbeat_snapshot_is_in_flight(monkeypatch):
    async def run():
        async with _stand(monkeypatch) as (worker, pool):

            class DelayedHeartbeat(_DelayedLeaseUpdate):
                async def fetch(self, sql, *args, **kwargs):
                    if "SET op_lease_until = now()" in sql:
                        self.update_entered.set()
                        await self.resume.wait()
                    return await self.pool.fetch(sql, *args, **kwargs)

            assert await worker.try_claim_accounts([ACCOUNT]) == [ACCOUNT]
            gate = DelayedHeartbeat(pool)
            monkeypatch.setattr(worker, "_db_pool", gate)
            renew = asyncio.create_task(worker.renew_leases())
            try:
                await asyncio.wait_for(gate.update_entered.wait(), 3)
                # This release has no delay of its own; only the older heartbeat
                # snapshot is intentionally outstanding.
                gate.execute = pool.execute
                await worker.release_accounts([ACCOUNT])
                assert await _lease(pool) == (False, None, None)
                assert not await asyncio.wait_for(
                    worker.try_claim_daily_background(OWNER, ACCOUNT), 3
                )
                assert gate.claim_acquisitions == 0
            finally:
                gate.resume.set()
                await asyncio.wait_for(renew, 3)

            assert await worker.try_claim_daily_background(OWNER, ACCOUNT)
            assert (await _lease(pool))[:2] == (True, worker._WORKER_ID)
            await worker.release_accounts([ACCOUNT])

    asyncio.run(run())


def test_cancelled_writer_does_not_leave_daily_admission_permanently_blocked(
    monkeypatch,
):
    async def run():
        async with _stand(monkeypatch) as (worker, pool):
            gate = _DelayedLeaseUpdate(pool)
            monkeypatch.setattr(worker, "_db_pool", gate)
            writer = asyncio.create_task(worker._reconcile_in_operation(gate))
            try:
                await asyncio.wait_for(gate.update_entered.wait(), 3)
                assert not await asyncio.wait_for(
                    worker.try_claim_daily_background(OWNER, ACCOUNT), 3
                )
                writer.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(writer, 3)
            finally:
                gate.resume.set()
                if not writer.done():
                    writer.cancel()
                    await asyncio.gather(writer, return_exceptions=True)

            assert await _lease(pool) == (False, None, None)
            assert await worker.try_claim_daily_background(OWNER, ACCOUNT)
            await worker.release_accounts([ACCOUNT])

    asyncio.run(run())


def test_unknown_ordinary_release_defers_before_issuing_a_new_daily_claim(monkeypatch):
    async def run():
        async with _stand(monkeypatch) as (worker, pool):

            class LostReleaseReply(_DelayedLeaseUpdate):
                async def execute(self, sql, *args, **kwargs):
                    await self.pool.execute(sql, *args, **kwargs)
                    raise ConnectionError("synthetic loss of the release reply")

            assert await worker.try_claim_accounts([ACCOUNT]) == [ACCOUNT]
            gate = LostReleaseReply(pool)
            monkeypatch.setattr(worker, "_db_pool", gate)
            await worker.release_accounts([ACCOUNT])

            assert await _lease(pool) == (False, None, None)
            assert not await worker.accounts_busy_now([ACCOUNT])
            assert not await worker.try_claim_daily_background(OWNER, ACCOUNT)
            assert gate.claim_acquisitions == 0

            # This new protection applies only to initiating daily warmup.
            # Legacy foreground admission continues through its own arbiter.
            assert await worker.try_claim_accounts([ACCOUNT]) == [ACCOUNT]
            assert (await _lease(pool))[:2] == (True, worker._WORKER_ID)
            monkeypatch.setattr(worker, "_db_pool", pool)
            await worker.release_accounts([ACCOUNT])

    asyncio.run(run())
