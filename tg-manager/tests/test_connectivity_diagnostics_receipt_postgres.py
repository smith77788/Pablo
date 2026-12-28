"""Signed connection diagnosis distinguishes a positive observation from a skipped probe."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(("probe", "ok", "outcome", "status"), [
    ({"status": "active", "restriction_checked": False}, True, "confirmed", "active"),
    ({"status": "active", "session_busy": True, "restriction_checked": False},
     False, "deferred", "unknown"),
    ({"status": "unknown", "restriction_checked": False}, False, "unconfirmed", "unknown"),
    ({"status": "session_expired"}, False, "unconfirmed", "session_expired"),
])
async def test_signed_diagnosis_preserves_probe_evidence(
    migrated_local_dsn, monkeypatch, probe, ok, outcome, status,  # noqa: F811
):
    from services import account_manager, mini_app_api
    from services.mini_app_auth import make_token

    secret, owner, other = "synthetic-connectivity-diagnosis", 894251, 894252
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    calls = []

    actual_check = account_manager.check_account_status_full
    if outcome == "deferred":
        monkeypatch.setattr(account_manager, "_try_acquire_session", lambda *_: False)
        monkeypatch.setattr(account_manager, "_retry_health_transport_close", lambda *_: False)

        def must_not_open(*_args, **_kwargs):
            pytest.fail("a deferred diagnostic opened a client")

        monkeypatch.setattr(account_manager, "_make_client", must_not_open)

    async def check(session, _acc, check_spambot):
        calls.append((session, _acc["first_name"], check_spambot))
        if outcome == "deferred":
            return await actual_check(session, _acc, check_spambot)
        return probe

    monkeypatch.setattr(account_manager, "check_account_status_full", check)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=2) as pool:
        own_id = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,first_name,is_active)
               VALUES($1,'fixture-phone','synthetic-own','Own test',TRUE) RETURNING id""", owner)
        foreign_id = await pool.fetchval(
            """INSERT INTO tg_accounts(owner_id,phone,session_str,first_name,is_active)
               VALUES($1,'fixture-phone-2','synthetic-foreign','Foreign test',TRUE) RETURNING id""", other)
        try:
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                route = "/api/miniapp/diag"
                async with client.get(route) as response:
                    assert response.status == 401
                assert not calls
                async with client.get(route, headers={
                    "Authorization": "Bearer " + make_token(owner, secret)
                }) as response:
                    assert response.status == 200
                    receipt = (await response.json())["live_test"]
                assert calls == [("synthetic-own", "Own test", False)]
                assert receipt["ok"] is ok
                assert receipt["status"] == status
                assert receipt["outcome"] == outcome
                assert receipt["account"] == "Own test"
                if outcome == "deferred":
                    assert receipt["latency_ms"] is None
                    assert receipt["via_proxy"] is None
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE id = ANY($1::int[])", [own_id, foreign_id])
