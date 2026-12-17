"""Periodic session monitor must prove current authority before opening a client."""
from __future__ import annotations

import asyncio

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "owned", "missing_pool", "other_pool", "admission_error", "new_owner",
        "new_session", "inactive", "new_proxy_url", "new_relay",
        "same_worker_lease", "other_worker_lease", "cancel_after_grant_before_client",
    ],
)
async def test_periodic_monitor_probes_only_current_confirmed_account(monkeypatch, case, migrated_local_dsn):
    # This is a global scan. Isolate its actual database, not the rows returned
    # to the scan: filtering in the mock could hide an ownership regression.
    dsn = migrated_local_dsn

    from services import account_manager as am
    from services import account_shield
    from services import op_worker as worker

    owner = 9718490
    session = "synthetic-session-monitor-authority"
    relay = "https://fixture-relay.invalid"
    proxy_url = "socks5://192.0.2.1:3128"
    probes = []
    scan_count = 0
    expected_holder = None
    previous_pool = worker._db_pool
    monkeypatch.setattr(worker, "_accounts_lock", asyncio.Lock())
    monkeypatch.setattr(worker, "_daily_lease_snapshot_gate", asyncio.Lock())
    monkeypatch.setattr(worker, "_accounts_in_use", set())
    monkeypatch.setattr(worker, "_daily_provisional_leases", {})
    monkeypatch.setattr(worker, "_daily_releases_in_flight", {})
    monkeypatch.setattr(worker, "_daily_uncertain_releases", set())
    monkeypatch.setattr(worker, "_daily_uncertain_release_overflow", False)
    monkeypatch.setattr(worker, "_operation_account_locks", {})
    monkeypatch.setattr(worker, "_op_shares", {})
    monkeypatch.setattr(worker, "_shutting_down", False)
    original_fetch = asyncpg.Pool.fetch

    async def no_guard(*_args, **_kwargs):
        return None

    def no_real_client(*_args, **_kwargs):
        pytest.fail("monitor admission test must not make a Telegram client")

    async def fail_claim(*_args, **_kwargs):
        raise OSError("fixture lease authority unavailable")

    async with (
        asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool,
        asyncpg.create_pool(dsn, min_size=1, max_size=2) as other,
    ):
        # Чужие аккаунты предыдущих тестов попадают в тот же SELECT монитора
        # и добавляют лишние пробы: owned ждал ровно одну, «чистые» кейсы — ноль.
        await pool.execute("DELETE FROM tg_accounts")
        proxy_id = await pool.fetchval(
            "INSERT INTO user_proxies(owner_id,proxy_url,is_active) "
            "VALUES($1,$2,TRUE) RETURNING id", owner, proxy_url,
        )
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,"
            "status_reason,session_conflict_at,proxy_id,cf_relay_url) "
            "VALUES($1,'fixture-monitor-authority',$2,TRUE,'active','previous observation',"
            "now()-interval '1 hour',$3,$4) RETURNING id",
            owner, session, proxy_id, relay,
        )

        async def current():
            return await pool.fetchrow(
                "SELECT owner_id, session_str, is_active, acc_status, status_reason,"
                " session_conflict_at, proxy_id, cf_relay_url, health_state_revision,"
                " in_operation, op_lease_owner, op_lease_until,"
                " op_lease_until > statement_timestamp() AS live"
                " FROM tg_accounts WHERE id=$1", aid,
            )

        async def scan_then_change(self, query, *args, **kwargs):
            nonlocal scan_count, expected_holder
            rows = await original_fetch(self, query, *args, **kwargs)
            if self is not pool or "a.session_conflict_at, a.foreign_session_hashes" not in query:
                return rows
            scan_count += 1
            if case == "new_owner":
                await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", aid, owner + 1)
            elif case == "new_session":
                await pool.execute("UPDATE tg_accounts SET session_str='synthetic-new' WHERE id=$1", aid)
            elif case == "inactive":
                await pool.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", aid)
            elif case == "new_proxy_url":
                await pool.execute(
                    "UPDATE user_proxies SET proxy_url='socks5://192.0.2.2:3128' WHERE id=$1", proxy_id)
            elif case == "new_relay":
                await pool.execute(
                    "UPDATE tg_accounts SET cf_relay_url='https://fixture-new-relay.invalid' WHERE id=$1", aid)
            elif case in {"same_worker_lease", "other_worker_lease"}:
                expected_holder = worker._WORKER_ID if case == "same_worker_lease" else "fixture-other-worker"
                await pool.execute(
                    "UPDATE tg_accounts SET in_operation=TRUE, op_lease_owner=$2,"
                    " op_lease_until=now()+interval '1 minute' WHERE id=$1", aid, expected_holder,
                )
            return rows

        async def simulated_probe(passed_session, *, _acc, **_kwargs):
            probes.append((passed_session, _acc, await current()))
            return {"status": "active", "restriction_checked": False}

        worker.init_op_worker_pool(None if case == "missing_pool" else other if case == "other_pool" else pool)
        monkeypatch.setattr(asyncpg.Pool, "fetch", scan_then_change)
        monkeypatch.setattr(am, "_make_client", no_real_client)
        monkeypatch.setattr(am, "check_account_status_full", simulated_probe)
        monkeypatch.setattr(account_shield, "get_shield_config", no_guard)
        if case == "admission_error":
            monkeypatch.setattr(worker, "try_claim_account", fail_claim)
            if hasattr(worker, "try_claim_session_monitor"):
                monkeypatch.setattr(worker, "try_claim_session_monitor", fail_claim)
        before = await current()
        try:
            if case == "cancel_after_grant_before_client":
                take_original = worker._take_session_monitor_lease
                committed, allow_return = asyncio.Event(), asyncio.Event()

                async def confirmed_before_open(*args):
                    result = await take_original(*args)
                    committed.set()
                    await allow_return.wait()
                    return result

                monkeypatch.setattr(worker, "_take_session_monitor_lease", confirmed_before_open)
                scanning = asyncio.create_task(am._check_all_sessions(pool))
                try:
                    await asyncio.wait_for(committed.wait(), 5)
                    ticket = worker._daily_provisional_leases[aid]
                    assert (await current())["live"]
                    scanning.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await scanning
                    assert probes == []
                    allow_return.set()
                    await asyncio.wait_for(ticket.task, 5)
                    await worker.renew_leases()
                finally:
                    allow_return.set()
                    if not scanning.done():
                        scanning.cancel()
                        await asyncio.gather(scanning, return_exceptions=True)
            else:
                await am._check_all_sessions(pool)
            assert scan_count == 1
            after = await current()
            assert after["acc_status"] == before["acc_status"]
            assert after["status_reason"] == before["status_reason"]
            if case == "owned":
                (used_session, account, grant), = probes
                assert used_session == session and account["id"] == aid and account["owner_id"] == owner
                assert account["proxy_url"] == proxy_url and account["cf_relay_url"] == relay
                assert grant["in_operation"] and grant["op_lease_owner"] == worker._WORKER_ID and grant["live"]
                assert after["session_conflict_at"] is None
            else:
                assert probes == [], "unconfirmed or stale account reached Telegram probe"
                assert after["session_conflict_at"] == before["session_conflict_at"]
            if expected_holder is not None:
                assert after["in_operation"] and after["op_lease_owner"] == expected_holder and after["live"]
            else:
                assert not after["in_operation"] and after["op_lease_owner"] is None
        finally:
            worker.init_op_worker_pool(previous_pool)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            await pool.execute("DELETE FROM user_proxies WHERE id=$1", proxy_id)
