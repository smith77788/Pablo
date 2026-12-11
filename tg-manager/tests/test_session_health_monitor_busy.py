"""The periodic health monitor cannot infer health from a local reservation."""
from __future__ import annotations

import logging
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("acc_status", "known_conflict"),
    [("unknown", True), ("unknown", False), ("spamblock", True)],
)
async def test_periodic_monitor_preserves_busy_session_evidence(
    monkeypatch, caplog, acc_status, known_conflict,
):
    from services import account_manager as am
    from services import account_shield, op_worker, session_monitor_verdict, session_watch

    row = {
        "id": 845001,
        "owner_id": 845002,
        "phone": "synthetic-phone",
        "session_str": "synthetic-periodic-monitor-busy",
        "health_state_revision": 7,
        "proxy_url": "socks5://proxy.invalid:1080",
        "cf_relay_url": "https://relay.invalid",
        "acc_status": acc_status,
        "session_conflict_at": object() if known_conflict else None,
    }
    pool = Mock()
    pool.fetch = AsyncMock(return_value=[row])
    pool.execute = AsyncMock(return_value="UPDATE 1")
    claim = AsyncMock(return_value=True)
    release = AsyncMock()
    settle = AsyncMock()
    session_record = AsyncMock()
    session_notify = AsyncMock()
    no_connector = Mock(side_effect=AssertionError("must not open another connection"))

    monkeypatch.setattr(op_worker, "try_claim_session_monitor", claim)
    monkeypatch.setattr(op_worker, "release_accounts", release)
    monkeypatch.setattr(am, "_make_client", no_connector)
    monkeypatch.setattr(account_shield, "get_shield_config", AsyncMock(return_value=None))
    monkeypatch.setattr(session_monitor_verdict, "settle", settle)
    monkeypatch.setattr(session_watch, "record", session_record)
    monkeypatch.setattr(session_watch, "notify_lost", session_notify)

    key = am._session_key(row["session_str"], row)
    assert am._try_acquire_session(key)
    try:
        with caplog.at_level(logging.INFO, logger=am.log.name):
            await am._check_all_sessions(pool)
        assert not am._try_acquire_session(key), "the existing session remains reserved"
    finally:
        am._release_session(key)

    claim.assert_awaited_once_with(
        pool, row["owner_id"], row["id"], revision=row["health_state_revision"],
        proxy_url=row["proxy_url"], relay_url=row["cf_relay_url"],
        session_str=row.get("session_str"),
    )
    release.assert_awaited_once_with([row["id"]])
    no_connector.assert_not_called()
    pool.execute.assert_not_awaited()
    settle.assert_not_awaited()
    session_record.assert_not_awaited()
    session_notify.assert_not_awaited()
    assert any(
        "checked=0 failed=0 busy=1 total=1" in message for message in caplog.messages
    )
