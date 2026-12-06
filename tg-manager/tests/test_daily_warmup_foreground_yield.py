"""No real Telegram: test the exact queue lookup and pre-claim daily branch."""
from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit

import asyncpg
import pytest

from services import account_warmer, foreground_session_priority as priority
from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY

DSN = os.getenv("INFRAGRAM_TEST_DSN")
OWNER, ACCOUNT = 1101, 2201
QUICK = {"account_ids": [ACCOUNT], "check_spambot": False}
PRIVATE = {
    "account_ids": [ACCOUNT, ACCOUNT + 1],
    "name_mode": "none",
    PRIVATE_ROSTER_VERSION_KEY: True,
}


def test_bounded_read_and_unknown_are_fail_closed(monkeypatch):
    async def scenario():
        pool = Mock()
        pool.fetch = AsyncMock(side_effect=ConnectionError("private diagnostic"))
        assert await priority.daily_yield_reason(pool, OWNER, ACCOUNT) == priority.UNCONFIRMED

        async def stalled(*_args):
            await asyncio.Event().wait()

        monkeypatch.setattr(priority, "_LOOKUP_TIMEOUT", 0.01)
        pool.fetch.side_effect = stalled
        assert await asyncio.wait_for(priority.daily_yield_reason(pool, OWNER, ACCOUNT), 0.2) == priority.UNCONFIRMED
        pool.fetch.assert_awaited()
        assert await priority.daily_yield_reason(pool, True, ACCOUNT) == priority.UNCONFIRMED

    asyncio.run(scenario())


@pytest.mark.parametrize(("reason", "claim_state"), [
    (priority.FOREGROUND, "error"),
    (priority.UNCONFIRMED, "error"),
    (None, "error"),
    (None, "missing"),
    (None, "denied"),
])
def test_daily_yield_and_unconfirmed_claim_never_open_session(monkeypatch, reason, claim_state):
    from services import account_manager, op_worker

    pool = Mock()
    pool.fetchrow = AsyncMock(return_value={"is_active": True, "acc_status": "active", "added_at": None})
    pool.execute = AsyncMock()
    monkeypatch.setattr(account_warmer, "_warmup_gate", AsyncMock(return_value=None))
    monkeypatch.setattr(account_warmer.db, "get_account_for_telethon", AsyncMock(return_value={"session_str": "fake"}))
    monkeypatch.setattr(account_warmer, "risk_hold", AsyncMock(return_value=None))
    monkeypatch.setattr(op_worker, "is_account_in_use", Mock(return_value=False))
    claim = AsyncMock(return_value=False)
    if claim_state == "missing":
        monkeypatch.delattr(op_worker, "try_claim_daily_background", raising=False)
    else:
        if claim_state == "error":
            claim.side_effect = ConnectionError("unconfirmed claim")
        monkeypatch.setattr(op_worker, "try_claim_daily_background", claim, raising=False)
    generic_claim = AsyncMock(side_effect=AssertionError("must not fall back to generic claim"))
    monkeypatch.setattr(op_worker, "try_claim_account", generic_claim)
    client = Mock(side_effect=AssertionError("must not create Telegram client"))
    monkeypatch.setattr(account_manager, "_make_client", client)
    note = AsyncMock()
    monkeypatch.setattr(account_warmer, "_note_skip", note)
    lookup = AsyncMock(return_value=reason)
    monkeypatch.setattr(priority, "daily_yield_reason", lookup)

    result = asyncio.run(account_warmer._run_daily_warmup_impl(
        pool, {}, ACCOUNT, OWNER, 7, 4, 19))

    assert result == {
        "actions_done": 0, "actions_ok": 0, "actions_fail": 0,
        "completed": False, "warmup_level": "light",
    }
    lookup.assert_awaited_once_with(pool, OWNER, ACCOUNT)
    if reason is None:
        note.assert_awaited_once_with(pool, 19, "Не удалось подтвердить эксклюзивный доступ к сессии")
        if claim_state == "missing":
            claim.assert_not_awaited()
        else:
            claim.assert_awaited_once_with(OWNER, ACCOUNT)
    else:
        note.assert_awaited_once_with(pool, 19, reason)
        claim.assert_not_awaited()
    generic_claim.assert_not_awaited()
    pool.execute.assert_not_awaited()
    client.assert_not_called()


@pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")
def test_exact_owner_session_only_and_resumes_on_next_check():
    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}

    async def scenario():
        conn = await asyncpg.connect(DSN)
        try:
            # Temp-only schema exercises the real query without touching app rows.
            await conn.execute("""
                CREATE TEMP TABLE tg_accounts(id bigint PRIMARY KEY, owner_id bigint NOT NULL);
                CREATE TEMP TABLE operation_queue (
                    id bigserial PRIMARY KEY, owner_id bigint NOT NULL, op_type text NOT NULL,
                    status text NOT NULL, params jsonb NOT NULL, total_items integer,
                    scheduled_for timestamptz, pause_requested boolean, requires_approval boolean
                );
            """)
            await conn.execute("INSERT INTO tg_accounts VALUES($1,$2),($1+1,$2)", ACCOUNT, OWNER)

            async def seed(params=QUICK, *, kind="check_accounts_health", owner=OWNER,
                           state="pending", future=False, pause=False, approval=False, total=1):
                return await conn.fetchval("""
                    INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,
                                                scheduled_for,pause_requested,requires_approval)
                    VALUES($1,$2,$3,$4::jsonb,$5,
                           CASE WHEN $6 THEN now()+interval '1 day' ELSE NULL END,$7,$8)
                    RETURNING id
                """, owner, kind, state, json.dumps(params), total, future, pause, approval)

            async def observe():
                return await priority.daily_yield_reason(conn, OWNER, ACCOUNT)

            assert await observe() is None
            assert await priority.daily_yield_reason(conn, OWNER + 1, ACCOUNT) == priority.UNCONFIRMED
            for payload, options in [
                (QUICK, {"owner": OWNER + 1}), (QUICK, {"state": "done"}),
                (QUICK, {"state": "paused"}), (QUICK, {"future": True}),
                (QUICK, {"pause": True}), (QUICK, {"approval": True}),
                (QUICK, {"kind": "mass_report"}), (QUICK, {"total": 9}),
                ({"account_ids": [ACCOUNT + 1], "check_spambot": False}, {}),
                ({**QUICK, "check_spambot": True}, {}),
                ({**QUICK, "cross_owner": True}, {}),
                ({**QUICK, "cross_owner": "false"}, {}),
                ({**QUICK, "stopped_account_ids": [ACCOUNT]}, {}),
                ({**QUICK, "custom": True}, {}),
                ({**PRIVATE, PRIVATE_ROSTER_VERSION_KEY: False}, {"kind": "bulk_create_channels"}),
                ({**PRIVATE, "username_template": "public"}, {"kind": "bulk_create_channels"}),
            ]:
                await seed(payload, **options)
                assert await observe() is None, (payload, options)

            for payload, options in [
                (QUICK, {}),
                ({**QUICK, "cross_owner": False}, {"state": "running"}),
                (PRIVATE, {"kind": "bulk_create_channels", "total": 2}),
            ]:
                operation = await seed(payload, **options)
                assert await observe() == priority.FOREGROUND
                await conn.execute("UPDATE operation_queue SET status='done' WHERE id=$1", operation)
                assert await observe() is None
        finally:
            await conn.close()

    asyncio.run(scenario())
