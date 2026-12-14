"""Signed account list with exact channel identities, synthetic data only."""
import os
from unittest.mock import AsyncMock
from urllib.parse import urlparse

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_accounts, mini_app_api
from services.mini_app_auth import make_token

_SECRET = "100001:synthetic-account-channel-signature"
_OWNER, _OTHER = 2050051001, 2050051002
_WIDE = -9223372036854775808


def _app(pool):
    app = web.Application()
    mini_app_accounts.setup_routes(app, pool)
    return app


def _signed(owner):
    return {"Authorization": "Bearer " + make_token(owner, _SECRET, sid="fixture-account-channel")}


def _path(account):
    return f"/api/miniapp/account/{account}/channels"


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="requires disposable PostgreSQL")
async def test_channel_list_matches_the_owned_account_and_keeps_exact_ids(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _SECRET)
    dsn = os.environ["INFRAGRAM_TEST_DSN"]
    assert urlparse(dsn).hostname in {"127.0.0.1", "::1", "localhost"}
    conn = await asyncpg.connect(dsn)
    tx = conn.transaction()
    await tx.start()
    try:
        accounts = []
        for pos, owner in enumerate((_OWNER, _OWNER, _OTHER)):
            accounts.append(await conn.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str) VALUES($1,$2,'test') RETURNING id",
                owner, f"+1000051000{pos}",
            ))
        own, empty, foreign = accounts
        await conn.execute(
            """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,members_count)
               SELECT $1,$2,n,'test-'||n,'channel',1 FROM generate_series(1,500) n""", _OWNER, own,
        )
        await conn.executemany(
            """INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,members_count)
               VALUES($1,$2,$3,$4,'channel',2)""",
            [(_OWNER, own, _WIDE, "exact"), (_OTHER, foreign, 77, "foreign"),
             (_OWNER, foreign, 8877, "owned but foreign account"),
             (_OTHER, own, 9977, "foreign but owned account")],
        )
        async with TestClient(TestServer(_app(conn))) as client:
            good = await client.get(_path(own), headers=_signed(_OWNER))
            assert good.status == 200
            data = await good.json()
            assert data["total"] == 501 and data["page"] == {"limit": 500, "shown": 500, "has_more": True}
            assert data["channels"][0]["channel_id_text"] == str(_WIDE)
            assert data["channels"][0]["channel_id"] == _WIDE
            assert data["channels"][-1]["channel_id"] == 499
            clear = await client.get(_path(empty), headers=_signed(_OWNER))
            assert clear.status == 200 and (await clear.json())["channels"] == []
            unavailable = await client.get(_path(foreign), headers=_signed(_OWNER))
            missing = await client.get(_path(2147483647), headers=_signed(_OWNER))
            assert unavailable.status == missing.status == 404
            assert await unavailable.json() == await missing.json()
            assert (await client.get(_path(2147483648), headers=_signed(_OWNER))).status == 400
            assert (await client.get(_path(own))).status == 401
    finally:
        await tx.rollback()
        await conn.close()


@pytest.mark.asyncio
async def test_channel_list_does_not_report_storage_failure_as_empty(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: _SECRET)
    pool = AsyncMock()
    pool.fetch.side_effect = asyncpg.PostgresConnectionError("synthetic internal diagnostic")
    pool.fetchval.side_effect = pool.fetch.side_effect
    async with TestClient(TestServer(_app(pool))) as client:
        reply = await client.get(_path(11), headers=_signed(_OWNER))
        assert reply.status == 503
        body = await reply.json()
        assert "channels" not in body and "diagnostic" not in str(body)
        assert pool.fetch.await_count == 1 and pool.fetchval.await_count == 0
