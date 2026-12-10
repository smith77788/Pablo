"""Current platform permission gates the exact read-only Account routes."""
import os
import uuid
from urllib.parse import urlsplit

import asyncpg
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services import mini_app_accounts, mini_app_api
from services.mini_app_auth import make_token


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["list", "card", "export"])
@pytest.mark.parametrize("grant", ["owner", "configured", "temporary", "expired", "cached", "revoked_after_read", "unavailable", "final_unavailable"])
async def test_account_platform_read_requires_current_grant(monkeypatch, route, grant):
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("isolated loopback PostgreSQL required")
    assert urlsplit(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    requester = 874100000000000 + uuid.uuid4().int % 7000000000000
    owner = requester + 1
    secret = "123456789:synthetic-only-credential-data"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    monkeypatch.setenv("ADMIN_IDS", str(requester) if grant in ("owner", "configured") else "")
    from bot.handlers import admin

    monkeypatch.setattr(admin, "_session_admins", {requester} if grant in (
        "expired", "cached", "revoked_after_read", "unavailable",
    ) else set())
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        own_id = foreign_id = None
        try:
            own_id = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,first_name,session_str,is_active) "
                "VALUES($1,'SYNTH-OWN','OWN-ACCOUNT-TEST','synthetic-owner-session',TRUE) RETURNING id", requester)
            foreign_id = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,first_name,session_str,is_active) "
                "VALUES($1,'SYNTH-FOREIGN','FOREIGN-ACCOUNT-TEST','synthetic-foreign-session',TRUE) RETURNING id", owner)
            if grant in ("temporary", "expired", "revoked_after_read", "final_unavailable"):
                await pool.execute(
                    "INSERT INTO platform_admin_sessions(user_id,granted_at,expires_at) "
                    "VALUES($1,now()-interval '2 days',now()+make_interval(days=>$2))",
                    requester, -1 if grant == "expired" else 1)
            checks, reads = 0, 0
            revoked = False

            class Witness:
                def __getattr__(self, key):
                    return getattr(pool, key)

                async def fetchval(self, sql, *args, **kwargs):
                    nonlocal checks
                    if "platform_admin_sessions" in sql:
                        checks += 1
                        if grant == "unavailable" or (grant == "final_unavailable" and checks == 2):
                            raise asyncpg.InterfaceError("synthetic permission store unavailable")
                    return await pool.fetchval(sql, *args, **kwargs)

                async def _after_data(self, sql):
                    nonlocal reads, revoked
                    if "FROM tg_accounts" in sql and "phone" in sql:
                        reads += 1
                        if grant == "revoked_after_read" and not revoked:
                            revoked = True
                            await pool.execute("DELETE FROM platform_admin_sessions WHERE user_id=$1", requester)

                async def fetch(self, sql, *args, **kwargs):
                    rows = await pool.fetch(sql, *args, **kwargs)
                    await self._after_data(sql)
                    return rows

                async def fetchrow(self, sql, *args, **kwargs):
                    row = await pool.fetchrow(sql, *args, **kwargs)
                    await self._after_data(sql)
                    return row

            app = web.Application()
            mini_app_accounts.setup_routes(app, Witness())
            async with TestClient(TestServer(app)) as client:
                path = {
                    "list": "/api/miniapp/accounts",
                    "card": f"/api/miniapp/account/{own_id if grant == 'owner' else foreign_id}",
                    "export": "/api/miniapp/accounts/export",
                }[route]
                if grant != "owner":
                    path += "?scope=all" if route == "export" else "?scope=platform"
                resp = await client.get(path, headers={"Authorization": "Bearer " + make_token(requester, secret)})
                payload = await resp.text()
                if grant == "owner":
                    assert resp.status == 200
                    assert "OWN-ACCOUNT-TEST" in payload
                    assert "FOREIGN-ACCOUNT-TEST" not in payload
                    assert checks == 0
                    if route == "card":
                        foreign = await client.get(
                            f"/api/miniapp/account/{foreign_id}",
                            headers={"Authorization": "Bearer " + make_token(requester, secret)},
                        )
                        assert foreign.status == 404
                        assert "FOREIGN-ACCOUNT-TEST" not in await foreign.text()
                elif grant in ("configured", "temporary"):
                    assert resp.status == 200
                    assert "FOREIGN-ACCOUNT-TEST" in payload
                    assert checks == (2 if grant == "temporary" else 0)
                    assert resp.headers.get("Cache-Control") == "no-store"
                    if route == "card" and grant == "temporary":
                        miss = "/api/miniapp/account/2147483647?scope=platform"
                        headers = {"Authorization": "Bearer " + make_token(requester, secret)}
                        missing = await client.get(miss, headers=headers)
                        assert missing.status == 404
                        await pool.execute("DELETE FROM platform_admin_sessions WHERE user_id=$1", requester)
                        denied = await client.get(miss, headers=headers)
                        assert denied.status == 403
                else:
                    assert resp.status == (503 if grant in ("unavailable", "final_unavailable") else 403)
                    assert "FOREIGN-ACCOUNT-TEST" not in payload and "SYNTH-FOREIGN" not in payload
                    assert "Content-Disposition" not in resp.headers
                    assert reads == int(grant in ("revoked_after_read", "final_unavailable"))
                    assert revoked == (grant == "revoked_after_read")
        finally:
            await pool.execute("DELETE FROM platform_admin_sessions WHERE user_id=$1", requester)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", [
                i for i in (own_id, foreign_id) if i is not None
            ])
