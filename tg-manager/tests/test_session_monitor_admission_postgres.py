"""Periodic session monitor must prove current authority before opening a client."""
from __future__ import annotations

import asyncio

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "owned", "missing_pool", "other_pool", "admission_error", "new_owner",
        "new_session", "inactive", "new_proxy_url", "new_relay",
        "same_worker_lease", "other_worker_lease", "unconfirmed_local_release",
    ],
)
async def test_periodic_monitor_probes_only_current_confirmed_account(monkeypatch, case, migrated_test_dsn):
    # The production monitor scans the whole fleet. Keep the fixture fleet in
    # its own database, not the shard DB populated by unrelated tests.
    dsn = migrated_test_dsn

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
        proxy_id = await pool.fetchval(
            "INSERT INTO user_proxies(owner_id,proxy_url,is_active) "
            "VALUES($1,$2,TRUE) RETURNING id", owner, proxy_url,
        )
        # Isolation must cover process-local account IDs too. A fresh DB
        # starts at ID 1, which can still be in fail-closed quarantine from
        # an earlier fixture's unacknowledged release. Never clear that set
        # just to make this otherwise unrelated monitor pass.
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(id,owner_id,phone,session_str,is_active,acc_status,"
            "status_reason,session_conflict_at,proxy_id,cf_relay_url) "
            "VALUES($1,$2,'fixture-monitor-authority',$3,TRUE,'active','previous observation',"
            "now()-interval '1 hour',$4,$5) RETURNING id",
            2_050_000_901, owner, session, proxy_id, relay,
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
        admission = {}
        if case == "owned":
            original_claim = worker.try_claim_session_monitor
            original_take = worker._take_session_monitor_lease

            async def observe_take(*args, **kwargs):
                grant = await original_take(*args, **kwargs)
                admission["db"] = {True: "granted", False: "denied", None: "unconfirmed"}[grant]
                return grant

            async def observe_claim(passed_pool, passed_owner, passed_id, **kwargs):
                loop = asyncio.get_running_loop()

                def other_loop(lock):
                    bound = getattr(lock, "_loop", None)
                    return bound is not None and bound is not loop

                # Report only gate names and booleans in CI, never the values
                # of owner, account, credentials, network route or the DSN.
                admission.update(
                    pool_matches=passed_pool is worker._db_pool,
                    identity_matches=passed_owner == owner and passed_id == aid,
                    shutdown=worker._shutting_down,
                    local_held=aid in worker._accounts_in_use,
                    provisional=aid in worker._daily_provisional_leases,
                    releasing=aid in worker._daily_releases_in_flight,
                    unknown_release=aid in worker._daily_uncertain_releases,
                    overflow=worker._daily_uncertain_release_overflow,
                    full=sum(t.exclusive_pool is None for t in worker._daily_provisional_leases.values())
                        >= worker._MAX_DAILY_PROVISIONALS,
                    account_lock=worker._accounts_lock.locked(),
                    snapshot_lock=worker._daily_lease_snapshot_gate.locked(),
                    other_loop_account_lock=other_loop(worker._accounts_lock),
                    other_loop_snapshot_lock=other_loop(worker._daily_lease_snapshot_gate),
                    db="not reached",
                )
                try:
                    result = await original_claim(passed_pool, passed_owner, passed_id, **kwargs)
                except Exception as exc:
                    admission["error_type"] = type(exc).__name__
                    raise
                admission["confirmed"] = result
                return result

            monkeypatch.setattr(worker, "_take_session_monitor_lease", observe_take)
            monkeypatch.setattr(worker, "try_claim_session_monitor", observe_claim)
        if case == "admission_error":
            monkeypatch.setattr(worker, "try_claim_account", fail_claim)
            if hasattr(worker, "try_claim_session_monitor"):
                monkeypatch.setattr(worker, "try_claim_session_monitor", fail_claim)
        before = await current()
        try:
            if case == "unconfirmed_local_release":
                # Make this account's own release uncertain via the real
                # release state machine. Copy only for this scenario so it
                # cannot leave test state behind or clear another quarantine.
                monkeypatch.setattr(worker, "_daily_uncertain_releases",
                                    worker._daily_uncertain_releases.copy())
                with monkeypatch.context() as release:
                    async def no_release_ack(ids):
                        assert ids == [aid]
                        return False

                    release.setattr(worker, "_db_release", no_release_ack)
                    await worker.release_accounts([aid])
                assert aid in worker._daily_uncertain_releases
            await am._check_all_sessions(pool)
            assert scan_count == 1
            after = await current()
            assert after["acc_status"] == before["acc_status"]
            assert after["status_reason"] == before["status_reason"]
            if case == "owned":
                assert len(probes) == 1, f"contact stub reached {len(probes)} times; admission gates: {admission}"
                assert admission.get("db") == "granted" and admission.get("confirmed") is True
                (used_session, account, grant), = probes
                assert used_session == session and account["id"] == aid and account["owner_id"] == owner
                assert account["proxy_url"] == proxy_url and account["cf_relay_url"] == relay
                assert grant["in_operation"] and grant["op_lease_owner"] == worker._WORKER_ID and grant["live"]
                assert after["session_conflict_at"] is None
            else:
                assert probes == [], "unconfirmed or stale account reached Telegram probe"
                assert after["session_conflict_at"] == before["session_conflict_at"]
                if case == "unconfirmed_local_release":
                    assert aid in worker._daily_uncertain_releases, "monitor must not lift an unconfirmed release"
            if expected_holder is not None:
                assert after["in_operation"] and after["op_lease_owner"] == expected_holder and after["live"]
            else:
                assert not after["in_operation"] and after["op_lease_owner"] is None
        finally:
            worker.init_op_worker_pool(previous_pool)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            await pool.execute("DELETE FROM user_proxies WHERE id=$1", proxy_id)
