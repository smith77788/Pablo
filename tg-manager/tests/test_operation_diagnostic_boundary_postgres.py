"""Outbound operation diagnostics mask fixture credentials before clipping."""
import os
from urllib.parse import urlsplit

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services import mini_app_api
from services.mini_app_auth import make_token


@pytest.mark.asyncio
async def test_masking_is_consistent_and_does_not_erase_durable_evidence(monkeypatch):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    owner, key = 97122541, "fixture-operation-diagnostic-signing-no-real-data"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    auth = lambda uid: {"Authorization": "Bearer " + make_token(uid, key)}
    # Invalid as production credentials: loopback-independent .invalid endpoint,
    # invented password, and a blob never supplied to any transport.
    fixture_pass = "synthetic-only-" + "p" * 215
    fixture_session = "1" + "Q" * 88
    target = f"https://fixture:{fixture_pass}@own.example.invalid/target"
    message = f"Ответ: socks5://fixture:{fixture_pass}@proxy.example.invalid {fixture_session}"
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        acct = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,first_name)"
            " VALUES($1,'fixture-boundary','fixture','Test account') RETURNING id", owner)
        op = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,total_items,done_items)"
            " VALUES($1,'mass_invite','failed',2,2) RETURNING id", owner)
        try:
            await pool.execute(
                "INSERT INTO operation_log(op_id,step_num,target,status,message,acc_id)"
                " VALUES($1,1,'@ordinary_example','ok','Нейтральная запись',$2),"
                " ($1,2,$3,'error',$4,$2)", op, acct, target, message)
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            app.on_startup.clear()
            base = "/api/miniapp/operation/" + str(op)
            paths = (base, base + "?view=live", base + "/log", base + "/log.csv",
                     "/api/miniapp/audit")
            async with TestClient(TestServer(app)) as client:
                pairs = []
                for path in paths:
                    r = await client.get(path, headers=auth(owner))
                    assert r.status == 200
                    body = await r.text()
                    pairs.append((path, body))
                exposed = [path for path, body in pairs
                           if "synthetic-only-" in body or fixture_session in body]
                assert not exposed
                for path, body in pairs:
                    assert "proxy.example.invalid" in body, f"lost diagnostic endpoint via {path}"
                assert "@ordinary_example" in pairs[2][1] and "Нейтральная запись" in pairs[3][1]
                assert "fixture:***@own.example.invalid" in pairs[2][1]
                blocked = await client.get(base + "/log.csv", headers=auth(owner + 1))
                assert blocked.status == 404
                audit = await client.get("/api/miniapp/audit", headers=auth(owner + 1))
                assert (await audit.json())["entries"] == []
            assert await pool.fetchval("SELECT message FROM operation_log WHERE op_id=$1 AND step_num=2", op) == message
        finally:
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op)
            await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2", acct, owner)


def test_long_diagnostic_never_returns_a_raw_partial_credential():
    from services.operation_evidence import safe_diagnostic_text

    assert safe_diagnostic_text(None) is None
    assert safe_diagnostic_text("") == ""
    oversized = "https://fixture:" + "p" * 8300 + "@example.invalid"
    assert safe_diagnostic_text(oversized, 15) == "Диагностика сли"
    assert safe_diagnostic_text("обычная причина") == "обычная причина"
