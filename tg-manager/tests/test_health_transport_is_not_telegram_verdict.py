"""A failed local transport cannot authenticate a Telegram account verdict."""
import importlib
import ssl

import pytest
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

@pytest.mark.asyncio
@pytest.mark.parametrize("transport_error", [
    ssl.SSLError("synthetic-route-detail: FLOOD_WAIT was not verified"),
    ConnectionError("synthetic-route-detail: two different ip addresses configured"),
    OSError("synthetic-route-detail: CA key is not registered in the system"),
    TimeoutError("synthetic-route-detail: USER_DEACTIVATED_BAN was not received"),
])
async def test_local_transport_does_not_supply_provider_evidence(monkeypatch, caplog, transport_error):
    from services import account_manager as am, session_monitor_verdict as monitor
    class Client:
        async def connect(self):
            raise transport_error
        def is_connected(self):
            return False
    class Pool:
        reads = 0
        async def fetchval(self, query, *_args, **_kwargs):
            assert query.startswith("SELECT EXISTS")
            self.reads += 1
            return True
        def acquire(self, **_kwargs):
            raise AssertionError("unknown health outcome attempted a status write")
    monkeypatch.setattr(am, "_make_client", lambda *_a, **_kw: Client())
    answer = await am.check_account_status_full("synthetic-fixture-session", check_spambot=True)
    assert answer["status"] == "unknown" and answer["restriction_checked"] is False
    assert not any(k in answer for k in ("session_conflict", "auth_error", "profile"))
    assert "synthetic-route-detail" not in caplog.text
    snapshot = {"id": 123, "owner_id": 456, "health_state_revision": 1,
                "cf_relay_url": None, "proxy_url": None,
                "session_conflict_at": None, "acc_status": "active"}
    pool = Pool()
    verdict = await monitor.settle(pool, snapshot, worker_id="fixture", result=answer)
    assert verdict.status == "active" and not verdict.observed and not verdict.changed
    assert verdict.conflict is None and verdict.confirmed_revision == 1 and pool.reads == 1

@pytest.mark.asyncio
@pytest.mark.parametrize(("error_name", "status"), [
    ("FloodWaitError", "cooldown"), ("AuthKeyDuplicatedError", "cooldown"),
    ("AuthKeyUnregisteredError", "session_expired"), ("UserDeactivatedBanError", "banned"),
])
async def test_typed_telegram_verdict_is_unchanged(monkeypatch, error_name, status):
    from services import account_manager as am
    errors = importlib.import_module("telethon.errors")
    # CI substitutes exception classes for the optional Telethon import.
    # Neither this test nor the code under test relies on its constructor.
    error_type = getattr(errors, error_name)
    err = error_type.__new__(error_type)
    Exception.__init__(err, "typed synthetic provider verdict")
    class Client:
        async def connect(self):
            raise err
        def is_connected(self):
            return False
    monkeypatch.setattr(am, "_make_client", lambda *_a, **_kw: Client())
    answer = await am.check_account_status_full("synthetic-fixture-session", check_spambot=True)
    assert answer["status"] == status



@pytest.mark.asyncio
async def test_unconfirmed_local_transport_retains_reported_restriction(monkeypatch, migrated_local_dsn):  # noqa: F811
    import asyncpg

    from services import account_manager as am, session_monitor_verdict as monitor

    class Client:
        async def connect(self):
            raise TimeoutError("synthetic local transport quoting USER_DEACTIVATED_BAN")

        def is_connected(self):
            return False

    monkeypatch.setattr(am, "_make_client", lambda *_a, **_kw: Client())
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        snapshot = await pool.fetchrow(
            """INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, acc_status, status_reason,
                                         op_lease_owner, op_lease_until)
               VALUES (16049,'synthetic','synthetic-fixture-session',TRUE,'frozen','previous evidence',
                       'fixture-worker',clock_timestamp()+interval '1 minute')
               RETURNING id,owner_id,health_state_revision,cf_relay_url,session_conflict_at,acc_status""")
        scoped = {**dict(snapshot), "proxy_url": None}
        evidence = await am.check_account_status_full("synthetic-fixture-session", check_spambot=True)
        decision = await monitor.settle(pool, scoped, worker_id="fixture-worker", result=evidence)
        assert not decision.observed and not decision.changed
        assert decision.confirmed_revision == snapshot["health_state_revision"]
        current = await pool.fetchrow(
            "SELECT acc_status,status_reason,health_state_revision FROM tg_accounts WHERE id=$1", snapshot["id"])
        assert tuple(current) == ("frozen", "previous evidence", snapshot["health_state_revision"])
        assert not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM account_status_events WHERE acc_id=$1)", snapshot["id"])
