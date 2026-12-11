import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_fleet
from services.mini_app_auth import make_token

_OVERVIEW = "/api/miniapp/fleet/diagnose"
_BLOCKED = _OVERVIEW + "/blocked?step=not_cooldown"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_OVERVIEW, _BLOCKED])
async def test_fleet_diagnostics_do_not_treat_postgresql_timeout_as_empty(monkeypatch, path):
    dsn = os.environ.get("INFRAGRAM_TEST_DSN", "")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    secret = "1:fixture-fleet-unreadable"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    owner, other, empty = 574562031, 574562032, 574562033

    def headers(uid):
        return {"Authorization": "Bearer " + make_token(uid, secret)}

    async with asyncpg.create_pool(dsn, min_size=1, max_size=2,
                                  server_settings={"statement_timeout": "200ms"}) as pool:
        async def insert(uid):
            return await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,trust_score,cooldown_until)"
                " VALUES($1,$2,'fixture-fleet-session',true,.75,NOW()+interval '5 minutes') RETURNING id",
                uid, f"fixture-fleet-unknown-{uid}")
        own_id = await insert(owner)
        await insert(other)
        blocker = await asyncpg.connect(dsn)
        try:
            app = web.Application()
            mini_app_fleet.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                async with blocker.transaction():
                    await blocker.execute("LOCK TABLE tg_accounts IN ACCESS EXCLUSIVE MODE")
                    miss = await client.get(path, headers=headers(owner))
                    payload = await miss.json()
                    assert miss.status == 503, payload
                    assert miss.headers.get("Cache-Control") == "no-store"
                    assert not {"total", "items", "funnel", "verdict"} & payload.keys()
                    unauthorized = await client.get(path)
                    assert unauthorized.status == 401

                response = await client.get(path, headers=headers(owner))
                observed = await response.json()
                assert response.status == 200
                if path == _BLOCKED:
                    assert observed["total"] == 1
                    assert [item["id"] for item in observed["items"]] == [own_id]
                else:
                    assert observed["funnel"]["total"] == 1
                    assert observed["verdict"]["key"] == "all_cooldown"

                response = await client.get(path, headers=headers(empty))
                assert response.status == 200
                observed = await response.json()
                if path == _BLOCKED:
                    assert observed["total"] == 0 and observed["items"] == []
                else:
                    assert observed["funnel"]["total"] == 0
                    assert observed["verdict"]["key"] == "no_accounts"
        finally:
            await blocker.close()
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id = ANY($1::bigint[])", [owner, other])


@pytest.mark.asyncio
async def test_diagnostics_and_selector_agree_on_absent_whitespace_session(monkeypatch):
    from services import resource_selector

    dsn = os.environ.get("INFRAGRAM_TEST_DSN", "")
    if not dsn or urlsplit(dsn).hostname != "127.0.0.1":
        pytest.skip("requires disposable loopback PostgreSQL")
    secret = "1:fixture-fleet-no-session"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    owner = 574562034
    headers = {"Authorization": "Bearer " + make_token(owner, secret)}
    async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
        aid = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,trust_score)"
            " VALUES($1,'fixture-fleet-whitespace',$2,true,.75) RETURNING id",
            owner, " \r\n\t ",
        )
        try:
            assert not await resource_selector.select_all_active(pool, owner, include_ids=[aid])
            app = web.Application()
            mini_app_fleet.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                res = await client.get(_OVERVIEW, headers=headers)
                assert res.status == 200
                payload = await res.json()
                assert payload["funnel"]["active"] == 1
                assert payload["funnel"]["with_session"] == 0
                assert payload["verdict"]["key"] == "no_session"
                res = await client.get(_OVERVIEW + "/blocked?step=with_session", headers=headers)
                assert res.status == 200
                blocked = await res.json()
                assert [x["id"] for x in blocked["items"]] == [aid]
        finally:
            await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", owner)
