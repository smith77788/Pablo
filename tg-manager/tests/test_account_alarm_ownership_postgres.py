"""Defensive security alerts require current ownership and durable evidence."""
from __future__ import annotations

import os
from datetime import timedelta
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import asyncpg
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "current",
    "old_owner",
    "transfer_during_preparation",
    "transfer_after_reservation",
    "successor_dedup",
    "replace_session_during_preparation",
    "journal_write_failed",
])
async def test_account_alarm_records_and_sends_only_current_owned_evidence(monkeypatch, case):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from database import db
    from services import account_alarm, owner_safeword

    owner, successor, marker = 9718492, 9718493, 73001
    sent = AsyncMock(return_value=True)
    monkeypatch.setattr(db, "notify_if_enabled", sent)
    found = {
        "seen_id": marker,
        "twofa_on": True,
        "events": [{"kind": account_alarm.KIND_WEB_LOGIN, "msg_id": marker}],
    }
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active) "
            "VALUES($1,'fixture-account-alarm-authority','synthetic-session',TRUE) RETURNING id",
            successor if case == "old_owner" else owner,
        )
        key = f"accsec:{aid}:{account_alarm.KIND_WEB_LOGIN}:{marker}"

        async def journal():
            return await pool.fetch(
                "SELECT owner_id,kind FROM account_security_events WHERE account_id=$1", aid,
            )

        async def prepare_safeword(_pool, recipient):
            assert recipient == owner
            if case in {"transfer_during_preparation", "replace_session_during_preparation"}:
                assert [(row["owner_id"], row["kind"]) for row in await journal()] == [
                    (owner, account_alarm.KIND_WEB_LOGIN),
                ]
                assert await pool.fetchval(
                    "SELECT service_seen_msg_id FROM tg_accounts WHERE id=$1", aid,
                ) == marker
                if case == "transfer_during_preparation":
                    await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", aid, successor)
                else:
                    await pool.execute(
                        "UPDATE tg_accounts SET session_str='synthetic-replacement' WHERE id=$1", aid,
                    )
            return ""

        monkeypatch.setattr(owner_safeword, "line", prepare_safeword)
        reservations = []
        if case in {"transfer_after_reservation", "successor_dedup"}:
            fetchval = asyncpg.Pool.fetchval

            async def reserve_then_transfer(db_pool, sql, *args, **kwargs):
                stamp = await fetchval(db_pool, sql, *args, **kwargs)
                if db_pool is pool and sql == account_alarm._RESERVE_OWNED_ALERT:
                    assert stamp is not None
                    reservations.append(stamp)
                    if case == "successor_dedup":
                        await pool.execute(
                            "UPDATE notification_dedup SET last_sent=$3 WHERE user_id=$1 AND dedup_key=$2",
                            owner, key, stamp + timedelta(seconds=1),
                        )
                    await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", aid, successor)
                return stamp

            monkeypatch.setattr(asyncpg.Pool, "fetchval", reserve_then_transfer)
        trigger_installed = False
        try:
            if case == "journal_write_failed":
                # Fail the actual statement after the account marker is written.
                # The trigger is confined to this local disposable database and row.
                await pool.execute(
                    f"""CREATE FUNCTION fixture_deny_account_alarm_event() RETURNS trigger
                        LANGUAGE plpgsql AS $$
                        BEGIN
                          IF NEW.account_id = {int(aid)} THEN
                            RAISE EXCEPTION 'synthetic journal fault';
                          END IF;
                          RETURN NEW;
                        END $$;
                        CREATE TRIGGER fixture_deny_account_alarm_event
                        BEFORE INSERT ON account_security_events FOR EACH ROW
                        EXECUTE FUNCTION fixture_deny_account_alarm_event();"""
                )
                trigger_installed = True

            revision = await pool.fetchval(
                "SELECT health_state_revision FROM tg_accounts WHERE id=$1", aid,
            )
            saved = await account_alarm.record(
                pool, {"id": aid, "owner_id": owner}, found, bot=object(), confirmed_revision=revision,
            )
            row = await pool.fetchrow("SELECT owner_id,service_seen_msg_id FROM tg_accounts WHERE id=$1", aid)
            rows = [(event["owner_id"], event["kind"]) for event in await journal()]
            dedup = await pool.fetchval(
                "SELECT EXISTS(SELECT 1 FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2)",
                owner, key,
            )

            if case == "current":
                assert saved == 1 and tuple(row) == (owner, marker)
                assert rows == [(owner, account_alarm.KIND_WEB_LOGIN)]
                sent.assert_awaited_once()
                assert sent.await_args.args[2:4] == (owner, "restriction")
                assert sent.await_args.kwargs["topic"] == "owner_security_dm"
                assert dedup
            elif case in {"transfer_during_preparation", "transfer_after_reservation", "successor_dedup",
                         "replace_session_during_preparation"}:
                expected_owner = owner if case == "replace_session_during_preparation" else successor
                assert saved == 1 and tuple(row) == (expected_owner, marker)
                assert rows == [(owner, account_alarm.KIND_WEB_LOGIN)]
                sent.assert_not_awaited()
                if case == "successor_dedup":
                    assert dedup
                    assert await pool.fetchval(
                        "SELECT last_sent FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2", owner, key,
                    ) == reservations[0] + timedelta(seconds=1)
                else:
                    assert not dedup, "an undelivered alert must not consume its dedup reservation"
                if case in {"transfer_after_reservation", "successor_dedup"}:
                    assert len(reservations) == 1
            else:
                assert (tuple(row), saved, rows, dedup, sent.await_count) == (
                    (successor if case == "old_owner" else owner, None), 0, [], False, 0,
                )
        finally:
            if trigger_installed:
                await pool.execute(
                    "DROP TRIGGER fixture_deny_account_alarm_event ON account_security_events;"
                    "DROP FUNCTION fixture_deny_account_alarm_event()"
                )
            await pool.execute("DELETE FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2", owner, key)
            await pool.execute("DELETE FROM account_security_events WHERE account_id=$1", aid)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1", aid)
