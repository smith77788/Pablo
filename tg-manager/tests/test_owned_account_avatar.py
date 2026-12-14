"""No real Telegram: verify the account photo boundary on the actual HTTP route."""
import asyncio
import base64
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services import mini_app_accounts, mini_app_api, mini_app_bots


@pytest.mark.asyncio
async def test_account_thumbnail_checks_current_owner_and_exact_identity(monkeypatch):
    monkeypatch.setattr(mini_app_api, "_get_uid",
                        lambda request: int(request.headers.get("X-Fixture-Owner", "0")) or None)
    import config
    monkeypatch.setattr(config, "BOT_TOKEN", "12:fixture")
    rows = {(32, 7): {"tg_user_id": 7001}, (33, 7): {"tg_user_id": None},
            (34, 7): {"tg_user_id": 7002}}
    read = AsyncMock(side_effect=lambda _, sql, account, owner: rows.get((account, owner)))
    monkeypatch.setattr(mini_app_api, "_safe_fetchrow", read)
    began, release = asyncio.Event(), asyncio.Event()

    async def fake_provider(_, user):
        if user == 7002:
            began.set()
            await release.wait()
        return b"\xff\xd8\xfffixture"

    provider = AsyncMock(side_effect=fake_provider)
    monkeypatch.setattr(mini_app_bots, "_telegram_bot_thumbnail", provider)
    app = web.Application()
    mini_app_accounts.setup_routes(app, None)
    auth = {"X-Fixture-Owner": "7"}
    a = "/api/miniapp/account/32/avatar"
    async with TestClient(TestServer(app)) as client:
        assert (await client.get(a)).status == 401
        assert (await client.get(a, headers={"X-Fixture-Owner": "8"})).status == 404
        assert (await client.get("/api/miniapp/account/099/avatar", headers=auth)).status == 400
        assert await (await client.get("/api/miniapp/account/33/avatar", headers=auth)).json() == {"avatar": None}
        assert provider.await_count == 0

        r = await client.get(a + "?user_id=9999", headers=auth)
        assert r.status == 200 and r.headers["Cache-Control"] == "private, no-store"
        assert await r.json() == {"avatar": base64.b64encode(b"\xff\xd8\xfffixture").decode()}
        assert provider.await_args.args == ("12:fixture", 7001)
        assert (await client.get(a, headers=auth)).status == 200 and provider.await_count == 1
        assert (await client.get(a, headers={"X-Fixture-Owner": "8"})).status == 404
        rows.pop((32, 7))
        assert (await client.get(a, headers=auth)).status == 404
        assert provider.await_count == 1

        p = asyncio.create_task(client.get("/api/miniapp/account/34/avatar", headers=auth))
        try:
            await asyncio.wait_for(began.wait(), 2)
            rows.pop((34, 7))
        finally:
            release.set()
        assert (await p).status == 404
    assert all("owner_id=$2" in c.args[1] for c in read.await_args_list)
