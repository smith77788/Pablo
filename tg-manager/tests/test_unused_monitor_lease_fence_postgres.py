"""A cancelled waiter never opens a transport, and only its exact lease can clear."""
from __future__ import annotations

import asyncio
import os
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "confirmed_idle", "renewed_same_worker", "foreign_worker", "changed_owner", "commit_unknown",
    "different_pool", "peer_locked", "rollback_unknown",
])
async def test_periodic_monitor_abandoned_lease_is_fenced(monkeypatch, case):
    dsn = os.getenv("INFRAGRAM_TEST_DSN", "")
    if urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")

    from services import op_worker as worker

    name = "test_migration_unused_monitor_" + uuid4().hex
    admin = await asyncpg.connect(dsn)
    owner, aid = 9718421, 71
    try:
        await admin.execute(f"CREATE DATABASE {name}")
        async with (
            asyncpg.create_pool(dsn, database=name, min_size=1, max_size=2) as pool,
            asyncpg.create_pool(dsn, database=name, min_size=1, max_size=2) as peer,
        ):
            await pool.execute("""
                CREATE TABLE public.tg_accounts (
                    id int PRIMARY KEY, owner_id bigint, is_active boolean,
                    health_state_revision bigint, session_str text, cf_relay_url text,
                    proxy_id bigint, in_operation boolean, op_lease_owner text,
                    op_lease_until timestamptz, status_reason text
                );
                CREATE TABLE public.user_proxies (id bigint PRIMARY KEY, proxy_url text, is_active boolean);
                INSERT INTO tg_accounts VALUES (71,9718421,true,0,'synthetic',NULL,NULL,false,NULL,NULL,'prior');
            """)
            for key, value in {
                "_db_pool": pool, "_accounts_lock": asyncio.Lock(), "_daily_lease_snapshot_gate": asyncio.Lock(),
                "_accounts_in_use": set(), "_daily_provisional_leases": {}, "_daily_releases_in_flight": {},
                "_daily_uncertain_releases": set(), "_daily_uncertain_release_overflow": False,
                "_shutting_down": False,
            }.items():
                monkeypatch.setattr(worker, key, value)

            acquired = asyncio.Event()
            settle_result = asyncio.Event()
            take_original = worker._take_session_monitor_lease

            cleanup_sql = []
            fetch = asyncpg.Connection.fetch
            fetchrow = asyncpg.Connection.fetchrow
            fetchval = asyncpg.Connection.fetchval

            async def observe_cleanup(conn, sql, *args, **kwargs):
                if "SET in_operation=FALSE, op_lease_until=NULL, op_lease_owner=NULL" in sql:
                    cleanup_sql.append(sql)
                return await fetch(conn, sql, *args, **kwargs)

            def inject_lost_grant_result(fn):
                async def invoke(conn, sql, *args, **kwargs):
                    result = await fn(conn, sql, *args, **kwargs)
                    if "health_state_revision=$5" in sql:
                        raise OSError("synthetic connection failure before COMMIT")
                    return result
                return invoke

            monkeypatch.setattr(asyncpg.Connection, "fetch", observe_cleanup)
            if case == "rollback_unknown":
                monkeypatch.setattr(asyncpg.Connection, "fetchrow", inject_lost_grant_result(fetchrow))
                monkeypatch.setattr(asyncpg.Connection, "fetchval", inject_lost_grant_result(fetchval))

            async def delayed_result(*args):
                result = await take_original(*args)
                acquired.set()
                await settle_result.wait()
                return None if case == "commit_unknown" else result

            async def probe():
                return await worker.try_claim_session_monitor(
                    pool, owner, aid, revision=0, proxy_url=None, relay_url=None,
                )

            async def record():
                return await peer.fetchrow(
                    "SELECT owner_id,in_operation,op_lease_owner,op_lease_until,status_reason "
                    "FROM tg_accounts WHERE id=71")
            monkeypatch.setattr(worker, "_take_session_monitor_lease", delayed_result)
            waiter = asyncio.create_task(probe())
            try:
                await asyncio.wait_for(acquired.wait(), 5)
                ticket = worker._daily_provisional_leases[aid]
                expected = None if case == "rollback_unknown" else worker._WORKER_ID
                assert (await record())["op_lease_owner"] == expected
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
                assert aid in worker._accounts_in_use
                # Pending result cannot be classified/released yet.
                await worker.renew_leases()
                assert (await record())["in_operation"] is (case != "rollback_unknown")
                if case == "renewed_same_worker":
                    # Deliberately retain the same nominal timestamp and owner;
                    # the old attempt's row version can no longer match.
                    await peer.execute("UPDATE tg_accounts SET in_operation=TRUE WHERE id=71")
                elif case == "foreign_worker":
                    await peer.execute("UPDATE tg_accounts SET op_lease_owner='peer-worker' WHERE id=71")
                elif case == "changed_owner":
                    await peer.execute("UPDATE tg_accounts SET owner_id=9718422 WHERE id=71")
                before = await record()
                settle_result.set()
                await asyncio.wait_for(ticket.task, 5)
                if case == "different_pool":
                    monkeypatch.setattr(worker, "_db_pool", peer)
                if case == "peer_locked":
                    # A separate transaction has a successor write in flight.
                    # Cleanup must neither wait for nor clear that generation.
                    async with peer.acquire() as peer_conn, peer_conn.transaction():
                        await peer_conn.execute(
                            "UPDATE tg_accounts SET op_lease_owner='peer-worker' WHERE id=71"
                        )
                        assert await asyncio.wait_for(worker.renew_leases(), 1) == 0
                        assert aid in worker._daily_provisional_leases
                    before = await record()
                    assert before["op_lease_owner"] == "peer-worker"
                await worker.renew_leases()
                if case == "confirmed_idle":
                    after = await record()
                    assert not after["in_operation"]
                    assert after["op_lease_owner"] is after["op_lease_until"] is None
                    assert after["status_reason"] == "prior"
                    assert aid not in worker._accounts_in_use and aid not in worker._daily_provisional_leases
                    assert await probe() is True
                    await worker.release_accounts([aid])
                    assert not (await record())["in_operation"]
                else:
                    assert await record() == before, "unknown or newer lease was modified"
                if case in {"commit_unknown", "rollback_unknown", "different_pool"}:
                    assert cleanup_sql == []
                if case == "rollback_unknown":
                    assert aid not in worker._accounts_in_use
            finally:
                settle_result.set()
                if not waiter.done():
                    waiter.cancel()
                    await asyncio.gather(waiter, return_exceptions=True)
                ticket = worker._daily_provisional_leases.get(aid)
                if ticket:
                    await asyncio.wait_for(ticket.task, 5)
    finally:
        try:
            await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        finally:
            await admin.close()
