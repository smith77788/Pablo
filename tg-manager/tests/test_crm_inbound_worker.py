"""Synthetic bot and disposable PostgreSQL only."""
import asyncio
from datetime import UTC, datetime
import os
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from services import crm_inbound_outbox as outbox, crm_inbound_worker as worker


@pytest.fixture
def fakes(monkeypatch):
    claim = outbox.AlertClaim(413, uuid4(), 100)
    claim_due = AsyncMock(return_value=claim)
    authorize = AsyncMock(return_value=True)
    finish = AsyncMock(return_value=True)
    monkeypatch.setattr(outbox, "claim_due", claim_due)
    monkeypatch.setattr(outbox, "authorize_claim", authorize)
    monkeypatch.setattr(outbox, "finish", finish)
    return claim, claim_due, authorize, finish


async def test_disabled_and_missing_transport_never_claim(fakes):
    _, claim_due, _, _ = fakes
    bot = AsyncMock()
    assert await worker.CrmInboundWorker(pool=object(), transport=bot).tick() == worker.TickResult.DISABLED
    assert await worker.CrmInboundWorker(pool=object(), enabled=True).tick() == worker.TickResult.UNAVAILABLE
    claim_due.assert_not_called()
    bot.assert_not_called()


@pytest.mark.parametrize(("receipt", "durable", "expected"), [
    (worker.TransportReceipt.DELIVERED, "delivered", worker.TickResult.DELIVERED),
    (worker.TransportReceipt.REFUSED, "not_sent", worker.TickResult.REFUSED),
    (worker.TransportReceipt.UNKNOWN, "unknown", worker.TickResult.UNKNOWN),
    (False, "unknown", worker.TickResult.UNKNOWN),
    (TimeoutError(), "unknown", worker.TickResult.UNKNOWN),
    (RuntimeError(), "unknown", worker.TickResult.UNKNOWN),
])
async def test_only_typed_definite_refusal_requeues(fakes, receipt, durable, expected):
    claim, _, _, finish = fakes
    pool = object()
    bot = AsyncMock(side_effect=receipt) if isinstance(receipt, BaseException) else AsyncMock(return_value=receipt)
    assert await worker.CrmInboundWorker(pool=pool, transport=bot, enabled=True).tick() == expected
    bot.assert_awaited_once_with(413, "Новые входящие в CRM: 100+", "#inbox")
    finish.assert_awaited_once_with(pool, claim, outcome=durable)


async def test_ambiguous_authorization_never_starts_bot(fakes):
    _, _, authorize, finish = fakes
    authorize.side_effect = TimeoutError()
    bot = AsyncMock()
    assert await worker.CrmInboundWorker(pool=object(), transport=bot, enabled=True).tick() == worker.TickResult.UNAVAILABLE
    bot.assert_not_called()
    finish.assert_not_called()


async def test_timeout_reports_unknown_and_lingers_without_new_tick(monkeypatch, fakes):
    _, claim_due, _, finish = fakes
    monkeypatch.setattr(worker, "_TRANSPORT_S", .02)
    cleanup = asyncio.Event()
    linger = asyncio.Event()

    async def bot(*args):
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            linger.set()
            await cleanup.wait()
            return worker.TransportReceipt.DELIVERED

    runner = worker.CrmInboundWorker(pool=object(), transport=bot, enabled=True)
    assert await asyncio.wait_for(runner.tick(), timeout=.5) == worker.TickResult.UNKNOWN
    await asyncio.wait_for(linger.wait(), timeout=.5)
    assert await runner.tick() == worker.TickResult.BUSY
    assert claim_due.await_count == 1
    assert finish.await_args.kwargs["outcome"] == "unknown"
    cleanup.set()
    await asyncio.gather(*runner._pending)


@pytest.mark.parametrize("barrier", ["quiet", "revoke", "unknown", "refused", "two_workers"])
async def test_durable_flow_with_two_independent_pools(monkeypatch, barrier):
    dsn = os.getenv("CRM_INBOUND_ALERT_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL fixture required")
    if urlsplit(dsn).hostname not in {"127.0.0.1", "::1", "localhost"}:
        pytest.fail("use local disposable PostgreSQL only")
    import asyncpg
    now = datetime(2026, 1, 2, 12, tzinfo=UTC)
    clock = [now]
    monkeypatch.setattr(outbox, "_now", lambda value: clock[0] if value is None else value)
    async with asyncpg.create_pool(dsn, min_size=1) as a, asyncpg.create_pool(dsn, min_size=1) as b:
        await a.execute("""
            TRUNCATE notification_settings, tg_accounts, inbox_messages, crm_inbound_alert_outbox;
            INSERT INTO tg_accounts VALUES (11,1001,TRUE,'active'),(12,1002,TRUE,'active');
        """)
        await outbox.set_enabled(a, owner_id=1001, authenticated_actor_id=1001, enabled=True)
        async with a.acquire() as conn, conn.transaction():
            await conn.execute("""
                INSERT INTO inbox_messages(owner_id,account_id,peer_user_id,msg_id,text_enc)
                    VALUES (1001,11,321,1,'never rendered');
            """)
            assert await outbox.enqueue(conn, owner_id=1001, account_id=11, peer_user_id=321, msg_id=1)
        clock[0] += outbox.BATCH_DELAY
        if barrier in {"quiet", "revoke"}:
            claim_due = outbox.claim_due

            async def claim_then_change(pool):
                claim = await claim_due(pool)
                if barrier == "quiet":
                    await b.execute("""
                        UPDATE notification_settings SET quiet_enabled=true,
                            quiet_start=12,quiet_end=13,tz='UTC' WHERE user_id=1001
                    """)
                else:
                    await outbox.set_enabled(b, owner_id=1001, authenticated_actor_id=1001, enabled=False)
                return claim

            monkeypatch.setattr(outbox, "claim_due", claim_then_change)

        receipt = worker.TransportReceipt.REFUSED if barrier == "refused" else worker.TransportReceipt.DELIVERED
        bot = AsyncMock(side_effect=TimeoutError()) if barrier == "unknown" else AsyncMock(return_value=receipt)
        one = worker.CrmInboundWorker(pool=a, transport=bot, enabled=True)
        two = worker.CrmInboundWorker(pool=b, transport=bot, enabled=True)
        if barrier == "two_workers":
            results = await asyncio.gather(one.tick(), two.tick())
            assert sorted(results) == sorted([worker.TickResult.DELIVERED, worker.TickResult.IDLE])
        else:
            expected = {"quiet": worker.TickResult.SUPPRESSED, "revoke": worker.TickResult.SUPPRESSED,
                        "unknown": worker.TickResult.UNKNOWN, "refused": worker.TickResult.REFUSED}
            assert await one.tick() == expected[barrier]
        if barrier in {"quiet", "revoke"}:
            bot.assert_not_called()
        else:
            bot.assert_awaited_once_with(1001, "Новые входящие в CRM: 1", "#inbox")
        if barrier == "unknown":
            clock[0] += outbox.MIN_GAP + outbox.LEASE
            assert await two.tick() == worker.TickResult.IDLE
            assert bot.await_count == 1
        if barrier == "refused":
            bot.return_value = worker.TransportReceipt.DELIVERED
            assert await two.tick() == worker.TickResult.IDLE
            clock[0] += outbox.MIN_GAP
            assert await two.tick() == worker.TickResult.DELIVERED
            assert bot.await_count == 2
