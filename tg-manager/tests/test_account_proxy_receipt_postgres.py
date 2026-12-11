"""Synthetic signed account-proxy receipt checks; no Telegram or proxy access."""
import uuid

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)

from services import mini_app_accounts, mini_app_api
from services.mini_app_auth import make_token


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["set_and_clear", "foreign_account", "foreign_proxy", "row_disappeared"])
async def test_account_proxy_receipt_matches_owner_scoped_write(monkeypatch, migrated_local_dsn, case):
    owner = 878000000000 + uuid.uuid4().int % 10000000
    outsider = owner + 1
    secret = "123456789:synthetic-proxy-receipt-only"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        existing, other = await pool.fetch(
            "INSERT INTO user_proxies(owner_id,proxy_url) VALUES($1,'fixture-owner'),($2,'fixture-foreign') RETURNING id",
            owner, outsider,
        )
        account = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,'fixture-proxy-receipt','synthetic') RETURNING id",
            owner,
        )
        class Witness:
            updates = 0
            unavailable = False

            def __getattr__(self, name):
                return getattr(pool, name)

            async def fetchval(self, sql, *args, **kw):
                value = await pool.fetchval(sql, *args, **kw)
                if (case == "row_disappeared" and "COUNT(*) FROM tg_accounts" in sql
                        and args == (account, owner) and value == 1):
                    self.unavailable = True
                    assert await pool.execute("DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2",
                                              account, owner) == "DELETE 1"
                return value

            async def execute(self, sql, *args, **kw):
                self.updates += int("UPDATE tg_accounts SET proxy_id" in sql)
                return await pool.execute(sql, *args, **kw)

            async def fetchrow(self, sql, *args, **kw):
                self.updates += int("UPDATE tg_accounts SET proxy_id" in sql)
                return await pool.fetchrow(sql, *args, **kw)

        witness = Witness()
        app = web.Application()
        mini_app_accounts.setup_routes(app, witness)
        path = f"/api/miniapp/account/{account}/proxy"
        uid = outsider if case == "foreign_account" else owner
        headers = {"Authorization": "Bearer " + make_token(uid, secret)}
        async with TestClient(TestServer(app)) as client:
            if case == "set_and_clear":
                for wanted in (existing["id"], existing["id"], None):
                    response = await client.post(path, headers=headers, json={"proxy_id": wanted})
                    assert response.status == 200
                    assert await response.json() == {"ok": True, "proxy_id": wanted}
                    assert await pool.fetchval("SELECT proxy_id FROM tg_accounts WHERE id=$1", account) == wanted
                assert witness.updates == 3
                return
            wanted = other["id"] if case == "foreign_proxy" else None
            response = await client.post(path, headers=headers, json={"proxy_id": wanted})
            assert response.status == 404
            assert (await response.json()).get("ok") is not True
            assert witness.updates == (1 if case == "row_disappeared" else 0)
            assert witness.unavailable is (case == "row_disappeared")
            remaining = await pool.fetchrow("SELECT proxy_id FROM tg_accounts WHERE id=$1", account)
            if case == "row_disappeared":
                assert remaining is None
            else:
                assert remaining is not None and remaining["proxy_id"] is None
