"""A provisional exclusive reservation never becomes a fictitious live holder."""
import asyncio
import os
from urllib.parse import urlsplit

import asyncpg
import pytest


async def _heartbeat_until_free(w, aid):
    """Такты heartbeat, пока бронь не снята. Проверке брони отведено 0,2 с:
    не успела на медленной машине, значит по замыслу бронь остаётся до
    следующего такта. Продлевать её нельзя ни на одном из них."""
    for _ in range(50):
        assert await w.renew_leases() == 0
        if not await w.accounts_busy_now([aid]):
            return
        await asyncio.sleep(0.05)
    pytest.fail("брошенная бронь так и не снята")


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", ["none", "ours", "foreign"])
@pytest.mark.parametrize("route", ["single", "batch", "shared"])
async def test_cancelled_provisional_is_not_renewed_or_released(monkeypatch, commit, route):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: route == "shared")
    monkeypatch.setattr(w, "_BG_HOLD_WAIT_S", 0)
    op_id = 9871201

    async def attempt(aid):
        if route == "single":
            return await w.try_claim_accounts([aid])
        return [row["id"] for row in await w._claim_available_accounts(op_id, [{"id": aid}])]
    entered, resume, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        aid = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
               VALUES(9718498,'fixture-exclusive-provisional','synthetic',TRUE) RETURNING id"""
        )
        previous = w._db_pool
        w.init_op_worker_pool(pool)
        real_claim = w._db_claim

        async def state():
            row = await pool.fetchrow(
                "SELECT in_operation,op_lease_owner,op_lease_until FROM tg_accounts WHERE id=$1", aid)
            return tuple(row)

        async def slow_claim(ids, *, confirmation_pool=None):
            assert confirmation_pool is pool
            assert ids == [aid]
            entered.set()
            try:
                await resume.wait()
                if commit == "ours":
                    return await real_claim(ids, confirmation_pool=confirmation_pool)
                if commit == "foreign":
                    await pool.execute("""
                        UPDATE tg_accounts SET in_operation=TRUE, op_lease_owner='fixture-other',
                            op_lease_until=clock_timestamp()+interval '1 hour' WHERE id=$1
                    """, aid)
                return []
            finally:
                finished.set()

        monkeypatch.setattr(w, "_db_claim", slow_claim)
        waiter = asyncio.create_task(attempt(aid))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            assert await asyncio.wait_for(w.renew_leases(), 1) == 0
            assert await state() == (False, None, None)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert aid not in w._operation_account_locks.get(op_id, set())
            assert await state() == (False, None, None)
            assert await w.accounts_busy_now([aid]) == {aid}
            assert not await attempt(aid)
            resume.set()
            await asyncio.wait_for(finished.wait(), 2)
            monkeypatch.setattr(w, "_db_claim", real_claim)
            before = await state()
            assert await w.renew_leases() == 0
            assert await state() == before
            if commit == "ours":
                assert before[1] == w._WORKER_ID
                assert await w.accounts_busy_now([aid]) == {aid}
                # Simulate natural expiration on the disposable DB.
                await pool.execute(
                    "UPDATE tg_accounts SET op_lease_until=clock_timestamp()-interval '1 second' WHERE id=$1",
                    aid,
                )
                await _heartbeat_until_free(w, aid)
            elif commit == "foreign":
                assert before[1] == "fixture-other"
                await _heartbeat_until_free(w, aid)
                assert await state() == before
            else:
                assert before == (False, None, None)
                await _heartbeat_until_free(w, aid)
                assert await state() == before
        finally:
            resume.set()
            async with w._accounts_lock:
                w._accounts_in_use.discard(aid)
                w._daily_provisional_leases.pop(aid, None)
                w._operation_account_locks.pop(op_id, None)
                w._claim_ledger.pop(op_id, None)
                w._op_shares.pop(aid, None)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            w.init_op_worker_pool(previous)


@pytest.mark.asyncio
async def test_acknowledged_claim_renews_only_confirmed_own_accounts(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w
    monkeypatch.setattr(w, "shared_ops_mode", lambda: False)

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        rows = await pool.fetch("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES(9718499,'fixture-exclusive-ordinary','synthetic',TRUE),
                  (9718499,'fixture-exclusive-other-worker','synthetic',TRUE)
            RETURNING id
        """)
        own, foreign = [row["id"] for row in rows]
        previous = w._db_pool
        w.init_op_worker_pool(pool)
        try:
            other_stamp = await pool.fetchval("""
                UPDATE tg_accounts SET in_operation=TRUE, op_lease_owner='fixture-other',
                    op_lease_until=clock_timestamp()+interval '1 hour' WHERE id=$1 RETURNING op_lease_until
            """, foreign)
            assert await w.try_claim_accounts([own, foreign]) == [own]
            assert not any(aid in w._daily_provisional_leases for aid in [own, foreign])
            assert await w.renew_leases() == 1
            assert await w.accounts_busy_now([own, foreign]) == {own}
            await w.release_accounts([own])
            assert await pool.fetchval(
                "SELECT op_lease_owner IS NULL AND NOT in_operation FROM tg_accounts WHERE id=$1", own,
            ) is True
            assert await pool.fetchval(
                "SELECT op_lease_until FROM tg_accounts WHERE id=$1", foreign,
            ) == other_stamp
        finally:
            async with w._accounts_lock:
                for aid in (own, foreign):
                    w._accounts_in_use.discard(aid)
                    w._daily_provisional_leases.pop(aid, None)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", [own, foreign])
            w.init_op_worker_pool(previous)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_wait", [False, True])
async def test_maintenance_gate_does_not_report_a_free_account_busy(monkeypatch, cancel_wait):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w
    monkeypatch.setattr(w, "shared_ops_mode", lambda: False)
    gate = asyncio.Lock()
    monkeypatch.setattr(w, "_daily_lease_snapshot_gate", gate)
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES(9718500,'fixture-slow-maintenance','synthetic',TRUE) RETURNING id
        """)
        previous = w._db_pool
        w.init_op_worker_pool(pool)
        attempt = None
        try:
            async with gate:
                attempt = asyncio.create_task(w.try_claim_accounts([aid]))
                # Slow local maintenance is not evidence that the account
                # is leased. An owner can still cancel the pending attempt.
                await asyncio.sleep(0.6)
                assert not attempt.done()
                assert not await w.accounts_busy_now([aid])
                if cancel_wait:
                    attempt.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await attempt
            if cancel_wait:
                assert await pool.fetchval(
                    "SELECT op_lease_owner IS NULL FROM tg_accounts WHERE id=$1", aid) is True
            else:
                assert await asyncio.wait_for(attempt, 2) == [aid]
        finally:
            if attempt and not attempt.done():
                attempt.cancel()
                await asyncio.gather(attempt, return_exceptions=True)
            await w.release_accounts([aid])
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            w.init_op_worker_pool(previous)


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("route", ["single", "batch", "shared"])
async def test_lost_claim_reply_is_reconciled_without_renewal(monkeypatch, committed, route):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import op_worker as w
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: route == "shared")
    monkeypatch.setattr(w, "_BG_HOLD_WAIT_S", 0)
    op_id = 9871202

    async def attempt(aid):
        if route == "single":
            return await w.try_claim_accounts([aid])
        return [row["id"] for row in await w._claim_available_accounts(op_id, [{"id": aid}])]
    async with asyncpg.create_pool(dsn, min_size=1, max_size=3) as pool:
        class LostReplyPool:
            armed = True

            def __getattr__(self, name):
                return getattr(pool, name)

            async def fetch(self, sql, *args, **kwargs):
                if self.armed and "RETURNING id" in sql and "make_interval" in sql:
                    self.armed = False
                    if committed:
                        await pool.fetch(sql, *args, **kwargs)
                    raise ConnectionError("synthetic lost claim reply")
                return await pool.fetch(sql, *args, **kwargs)

        aid = await pool.fetchval("""
            INSERT INTO tg_accounts(owner_id,phone,session_str,is_active)
            VALUES(9718501,'fixture-unknown-reply','synthetic',TRUE) RETURNING id
        """)
        previous = w._db_pool
        connection = LostReplyPool()
        w.init_op_worker_pool(connection)
        try:
            assert await attempt(aid) == []
            assert not connection.armed
            ticket = w._daily_provisional_leases.get(aid)
            assert ticket and ticket.abandoned
            before = await pool.fetchrow(
                "SELECT op_lease_owner,op_lease_until FROM tg_accounts WHERE id=$1", aid,
            )
            assert before["op_lease_owner"] == (w._WORKER_ID if committed else None)
            assert await w.renew_leases() == 0
            assert await pool.fetchrow(
                "SELECT op_lease_owner,op_lease_until FROM tg_accounts WHERE id=$1", aid,
            ) == before
            if committed:
                assert await attempt(aid) == []
                await pool.execute("""
                    UPDATE tg_accounts SET op_lease_until=now()-interval '1 second' WHERE id=$1
                """, aid)
            await _heartbeat_until_free(w, aid)
            assert aid not in w._daily_provisional_leases
            assert await attempt(aid) == [aid]
            if route == "single":
                await w.release_accounts([aid])
            else:
                await w.release_operation_accounts(op_id)
        finally:
            async with w._accounts_lock:
                w._accounts_in_use.discard(aid)
                w._daily_provisional_leases.pop(aid, None)
                w._operation_account_locks.pop(op_id, None)
                w._claim_ledger.pop(op_id, None)
                w._op_shares.pop(aid, None)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            w.init_op_worker_pool(previous)
