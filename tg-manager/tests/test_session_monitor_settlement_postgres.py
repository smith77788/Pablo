"""Late monitor observations cannot overwrite a replacement Telegram session."""
from __future__ import annotations

import os
from datetime import timedelta
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest


async def _sweep_only(pool, aid: int) -> list[int]:
    """Сузить проход монитора до одного аккаунта — и вернуть, кого спрятали.

    `_check_all_sessions` берёт ВСЕ активные аккаунты базы, а тест утверждает
    «проверен ровно мой». В одиночку он зелёный, в наборе красный: соседние
    файлы оставляют свои аккаунты, и проход честно проверяет и их (на этой базе
    их набралось 65). Тот же класс, что чужие pending-строки в тестах очереди:
    фикстура обязана убирать чужое, а не надеяться на пустую базу.

    Прячем ровно тем признаком, которым монитор пропускает занятые аккаунты
    (`in_operation`), и возвращаем список, чтобы снять признак в finally.
    """
    rows = await pool.fetch(
        "UPDATE tg_accounts SET in_operation=TRUE"
        " WHERE id <> $1 AND is_active = TRUE AND session_str IS NOT NULL"
        "   AND COALESCE(in_operation, FALSE) = FALSE RETURNING id", aid,
    )
    return [int(r["id"]) for r in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "status"),
    [
        ("new_owner", "active"),
        ("new_session", "session_expired"),
        ("inactive", "cooldown"),
        ("new_health", "cooldown"),
        ("new_proxy", "active"),
        ("new_relay", "active"),
        ("new_conflict", "active"),
        ("new_worker", "session_expired"),
        ("expired_lease", "cooldown"),
        ("none", "active"),
        ("none", "cooldown"),
        ("no_prior_conflict", "cooldown"),
        ("none", "session_expired"),
        ("none", "unknown"),
        ("stale_callback", "active"),
        ("event_write_failed", "session_expired"),
    ],
)
async def test_periodic_monitor_settles_only_its_current_observation(monkeypatch, change, status):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from services import account_alarm, account_shield, session_watch
    from services import account_manager as am
    from services import op_worker as worker
    from services import session_monitor_verdict

    owner = 9718491
    session = "synthetic-session-monitor-settlement"
    watch_record = AsyncMock()
    watch_notify = AsyncMock()
    alarm_inspect = AsyncMock(return_value={})
    guard = AsyncMock(return_value={})
    probes = []
    evidence_at_result = []
    previous_pool = worker._db_pool

    def no_real_client(*_args, **_kwargs):
        pytest.fail("settlement test must not construct a Telegram client")

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        proxy_id = await pool.fetchval(
            "INSERT INTO user_proxies(owner_id,proxy_url,is_active) "
            "VALUES($1,'socks5://192.0.2.10:3128',TRUE) RETURNING id", owner,
        )
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,"
            "status_reason,session_conflict_at,proxy_id,cf_relay_url) "
            "VALUES($1,'fixture-monitor-settlement',$2,TRUE,'active','previous evidence',"
            "now()-interval '1 hour',$3,'https://fixture-settlement.invalid') RETURNING id",
            owner, session, proxy_id,
        )

        if change == "no_prior_conflict":
            await pool.execute("UPDATE tg_accounts SET session_conflict_at=NULL WHERE id=$1", aid)

        async def events():
            return await pool.fetch(
                "SELECT owner_id,old_status,new_status,reason,source FROM account_status_events"
                " WHERE acc_id=$1 ORDER BY id", aid,
            )

        async def evidence():
            return await pool.fetchrow(
                "SELECT owner_id,session_str,is_active,acc_status,status_reason,status_checked_at,"
                " session_conflict_at,health_state_revision,cf_relay_url FROM tg_accounts WHERE id=$1", aid,
            )

        async def simulated_probe(passed_session, *, _acc, on_alive, **_kwargs):
            probes.append((passed_session, _acc["id"]))
            assert await pool.fetchval(
                "SELECT op_lease_owner=$2 AND op_lease_until>statement_timestamp()"
                " FROM tg_accounts WHERE id=$1", aid, worker._WORKER_ID,
            )
            if change in {"new_owner", "stale_callback"}:
                await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", aid, owner + 1)
            elif change == "new_session":
                await pool.execute("UPDATE tg_accounts SET session_str='synthetic-replacement' WHERE id=$1", aid)
            elif change == "inactive":
                await pool.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", aid)
            elif change == "new_health":
                await pool.execute(
                    "UPDATE tg_accounts SET acc_status='banned',status_reason='newer evidence',"
                    "status_checked_at=statement_timestamp() WHERE id=$1", aid,
                )
            elif change == "new_proxy":
                await pool.execute(
                    "UPDATE user_proxies SET proxy_url='socks5://192.0.2.11:3128' WHERE id=$1", proxy_id,
                )
            elif change == "new_relay":
                await pool.execute(
                    "UPDATE tg_accounts SET cf_relay_url='https://fixture-replacement.invalid' WHERE id=$1", aid,
                )
            elif change == "new_conflict":
                await pool.execute(
                    "UPDATE tg_accounts SET session_conflict_at=statement_timestamp() WHERE id=$1", aid,
                )
            elif change == "new_worker":
                await pool.execute(
                    "UPDATE tg_accounts SET op_lease_owner='fixture-successor',"
                    "op_lease_until=statement_timestamp()+interval '1 minute' WHERE id=$1", aid,
                )
            elif change == "expired_lease":
                await pool.execute(
                    "UPDATE tg_accounts SET op_lease_until=statement_timestamp()-interval '1 second' WHERE id=$1", aid,
                )
            evidence_at_result.append(await evidence())
            result = {"status": status, "restriction_checked": False, "reason": "synthetic probe"}
            if status == "active":
                result["profile"] = {"authorizations": [], "own_session_created": 0}
            if change == "stale_callback":
                await on_alive(object(), result["profile"])
            if status == "cooldown":
                result["session_conflict"] = True
            return result

        monkeypatch.setattr(am, "_make_client", no_real_client)
        monkeypatch.setattr(am, "check_account_status_full", simulated_probe)
        cfg = None
        if change == "stale_callback":
            from types import SimpleNamespace

            cfg = SimpleNamespace(guard_sessions=True, guard_twofa=False, guard_reserve=False)
        monkeypatch.setattr(account_shield, "get_shield_config", AsyncMock(return_value=cfg))
        monkeypatch.setattr(account_alarm, "inspect", alarm_inspect)
        monkeypatch.setattr(session_watch, "guard", guard)
        monkeypatch.setattr(session_watch, "record", watch_record)
        monkeypatch.setattr(session_watch, "notify_lost", watch_notify)
        if change == "event_write_failed":
            execute = asyncpg.Connection.execute

            async def fail_enrichment(conn, query, *args, **kwargs):
                if query == session_monitor_verdict._ENRICH_EVENT:
                    raise OSError("synthetic event storage failure after the verdict update")
                return await execute(conn, query, *args, **kwargs)

            monkeypatch.setattr(asyncpg.Connection, "execute", fail_enrichment)
        # The monitor's admission reads op_worker globals; another test in the
        # same CI shard can leave them set (shutdown, held or uncertain leases).
        monkeypatch.setattr(worker, "_shutting_down", False)
        monkeypatch.setattr(worker, "_accounts_in_use", set())
        monkeypatch.setattr(worker, "_daily_provisional_leases", {})
        monkeypatch.setattr(worker, "_daily_releases_in_flight", {})
        monkeypatch.setattr(worker, "_daily_uncertain_releases", set())
        monkeypatch.setattr(worker, "_daily_uncertain_release_overflow", False)
        worker.init_op_worker_pool(pool)
        hidden = await _sweep_only(pool, aid)
        try:
            await am._check_all_sessions(pool)
            assert probes == [(session, aid)]
            (as_returned,) = evidence_at_result
            after = await evidence()
            if change == "stale_callback":
                alarm_inspect.assert_not_awaited()
                guard.assert_not_awaited()
            if change == "none" and status == "session_expired":
                assert after["acc_status"] == status and after["status_reason"] == "synthetic probe"
                watch_notify.assert_awaited_once()
                assert watch_notify.await_args.args[1]["owner_id"] == owner
                watch_record.assert_not_awaited()
            elif change == "none" and status == "active":
                assert after["session_conflict_at"] is None
                assert after["acc_status"] == "active" and after["status_reason"] == "previous evidence"
                watch_record.assert_awaited_once()
            elif status == "cooldown" and change in {"none", "no_prior_conflict"}:
                assert after["session_conflict_at"] is not None
                if change == "none":
                    assert after["session_conflict_at"] > as_returned["session_conflict_at"]
                    assert after["acc_status"] == "cooldown" and after["status_reason"] == "synthetic probe"
                else:
                    assert after["acc_status"] == "active" and after["status_reason"] == "previous evidence"
                watch_record.assert_not_awaited()
            else:
                assert after == as_returned, "late or unconfirmed observation changed current account evidence"
                watch_record.assert_not_awaited()
            if (change, status) != ("none", "session_expired"):
                watch_notify.assert_not_awaited()
            status_events = await events()
            if change == "none" and status in {"cooldown", "session_expired"}:
                (event,) = status_events
                assert tuple(event) == (owner, "active", status, "synthetic probe", "session_health")
            elif change != "new_health":
                assert not status_events
            else:
                (event,) = status_events
                assert event["new_status"] == "banned" and event["source"] != "session_health"
            if change == "new_worker":
                assert await pool.fetchval(
                    "SELECT op_lease_owner='fixture-successor' AND in_operation FROM tg_accounts WHERE id=$1", aid,
                )
            else:
                assert await pool.fetchval(
                    "SELECT op_lease_owner IS NULL AND NOT in_operation FROM tg_accounts WHERE id=$1", aid,
                )
        finally:
            worker.init_op_worker_pool(previous_pool)
            if hidden:
                await pool.execute(
                    "UPDATE tg_accounts SET in_operation=FALSE WHERE id = ANY($1::bigint[])", hidden)
            await pool.execute("DELETE FROM account_status_events WHERE acc_id=$1", aid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
            await pool.execute("DELETE FROM user_proxies WHERE id=$1", proxy_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unchanged", "status_changes", "new_auth_after_verdict", "new_auth_after_noop"])
async def test_periodic_alarm_uses_the_exact_confirmed_observation(monkeypatch, case):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from database import db
    from services import account_alarm, account_shield, owner_safeword, session_watch
    from services import account_manager as am
    from services import op_worker as worker

    owner, marker = 9718494, 74001
    status_changes = case in {"status_changes", "new_auth_after_verdict"}
    replaced = case.startswith("new_auth")
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(db, "notify_if_enabled", sent)
    monkeypatch.setattr(owner_safeword, "line", AsyncMock(return_value=""))
    monkeypatch.setattr(account_shield, "get_shield_config", AsyncMock(return_value=None))
    monkeypatch.setattr(account_alarm, "inspect", AsyncMock(return_value={
        "seen_id": marker,
        "events": [{"kind": account_alarm.KIND_WEB_LOGIN, "msg_id": marker}],
    }))

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        fixture = await pool.fetchrow(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
               VALUES($1,'fixture-monitor-alarm-proof','synthetic-original',TRUE,$2)
               RETURNING id,health_state_revision""",
            owner, "cooldown" if status_changes else "active",
        )
        aid, initial_revision = fixture["id"], fixture["health_state_revision"]

        async def simulated_probe(session, *, _acc, on_alive, **_kwargs):
            assert session == "synthetic-original" and _acc["id"] == aid
            profile = {"authorizations": [], "own_session_created": 0}
            await on_alive(object(), profile)
            return {"status": "active", "restriction_checked": True, "profile": profile}

        async def after_verdict(*_args, **_kwargs):
            row = await pool.fetchrow(
                "SELECT acc_status,health_state_revision FROM tg_accounts WHERE id=$1", aid,
            )
            assert tuple(row) == ("active", initial_revision + int(status_changes))
            if replaced:
                await pool.execute(
                    "UPDATE tg_accounts SET session_str='synthetic-replacement' WHERE id=$1", aid,
                )

        handoff = AsyncMock(side_effect=after_verdict)
        monkeypatch.setattr(am, "check_account_status_full", simulated_probe)
        monkeypatch.setattr(session_watch, "record", handoff)

        def no_real_client(*_args, **_kwargs):
            pytest.fail("must not construct a Telegram client")

        monkeypatch.setattr(am, "_make_client", no_real_client)
        previous_pool = worker._db_pool
        worker.init_op_worker_pool(pool)
        key = f"accsec:{aid}:{account_alarm.KIND_WEB_LOGIN}:{marker}"
        try:
            await am._check_all_sessions(pool, bot=object())
            handoff.assert_awaited_once()
            marker_saved = await pool.fetchval(
                "SELECT service_seen_msg_id FROM tg_accounts WHERE id=$1", aid,
            )
            events = await pool.fetch(
                "SELECT owner_id,kind FROM account_security_events WHERE account_id=$1", aid,
            )
            reserved = await pool.fetchval(
                "SELECT EXISTS(SELECT 1 FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2)",
                owner, key,
            )
            expected = (None, [], 0, False) if replaced else (
                marker, [(owner, account_alarm.KIND_WEB_LOGIN)], 1, True,
            )
            assert (marker_saved, [tuple(row) for row in events], sent.await_count, reserved) == expected
        finally:
            worker.init_op_worker_pool(previous_pool)
            await pool.execute("DELETE FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2", owner, key)
            await pool.execute("DELETE FROM account_security_events WHERE account_id=$1", aid)
            await pool.execute("DELETE FROM account_status_events WHERE acc_id=$1", aid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "current", "reauthed", "recovered", "inactive", "new_owner",
    "reauthed_at_reservation", "newer_reservation", "provider_declined",
])
async def test_periodic_lost_notice_requires_current_failed_authorization(monkeypatch, case):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from database import db
    from services import account_manager as am
    from services import account_shield, session_monitor_verdict as verdict, session_watch
    from services import op_worker as worker

    owner = 9718495
    sent = AsyncMock(return_value=case != "provider_declined")
    monkeypatch.setattr(db, "notify_if_enabled", sent)
    monkeypatch.setattr(account_shield, "get_shield_config", AsyncMock(return_value=None))

    async def simulated_probe(session, **_kwargs):
        assert session == "synthetic-lost-notice"
        return {"status": "session_expired", "reason": "synthetic unavailable authorization"}

    def no_real_client(*_args, **_kwargs):
        pytest.fail("must not construct a Telegram client")

    monkeypatch.setattr(am, "check_account_status_full", simulated_probe)
    monkeypatch.setattr(am, "_make_client", no_real_client)

    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        aid = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status)
               VALUES($1,'fixture-lost-notice','synthetic-lost-notice',TRUE,'active') RETURNING id""",
            owner,
        )
        original_settle = verdict.settle
        mutations = {
            "reauthed": "session_str='synthetic-replacement'",
            "recovered": "acc_status='active', status_checked_at=clock_timestamp()",
            "inactive": "is_active=FALSE",
            "new_owner": "owner_id=owner_id+1",
        }

        async def settle_and_change(*args, **kwargs):
            settled = await original_settle(*args, **kwargs)
            assert settled is not None and settled.status == "session_expired"
            if case in mutations:
                await pool.execute("UPDATE tg_accounts SET " + mutations[case] + " WHERE id=$1", aid)
            return settled

        monkeypatch.setattr(verdict, "settle", settle_and_change)
        previous_pool = worker._db_pool
        worker.init_op_worker_pool(pool)
        key = f"sess_expired:{aid}"
        successors = []
        fetchval = asyncpg.Pool.fetchval

        async def reserve_then_replace(db_pool, query, *args, **kwargs):
            stamp = await fetchval(db_pool, query, *args, **kwargs)
            if db_pool is pool and query == session_watch._RESERVE_LOST_NOTICE:
                assert stamp is not None
                await pool.execute(
                    "UPDATE tg_accounts SET session_str='synthetic-replacement' WHERE id=$1", aid,
                )
                if case == "newer_reservation":
                    successor = stamp + timedelta(seconds=1)
                    await pool.execute(
                        "UPDATE notification_dedup SET last_sent=$3 WHERE user_id=$1 AND dedup_key=$2",
                        owner, key, successor,
                    )
                    successors.append(successor)
            return stamp

        if case in {"reauthed_at_reservation", "newer_reservation"}:
            monkeypatch.setattr(asyncpg.Pool, "fetchval", reserve_then_replace)
        try:
            await am._check_all_sessions(pool, bot=object())
            reserved = await pool.fetchval(
                "SELECT EXISTS(SELECT 1 FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2)",
                owner, key,
            )
            if case in {"current", "provider_declined"}:
                sent.assert_awaited_once()
                assert sent.await_args.args[2:4] == (owner, "restriction")
                assert reserved is (case == "current")
            else:
                sent.assert_not_awaited()
                assert reserved is (case == "newer_reservation")
                if reserved:
                    assert await pool.fetchval(
                        "SELECT last_sent FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2",
                        owner, key,
                    ) == successors[0]
        finally:
            worker.init_op_worker_pool(previous_pool)
            await pool.execute("DELETE FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2", owner, key)
            await pool.execute("DELETE FROM account_status_events WHERE acc_id=$1", aid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
