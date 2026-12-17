"""Authenticated, strictly typed chat thumbnails; no Telegram network."""
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services import bot_api, mini_app_api, mini_app_bots, mini_app_channels as channels


@pytest.mark.asyncio
async def test_channel_thumbnail_needs_direct_tenant_admin_even_on_cache_hit(monkeypatch):
    import config
    monkeypatch.setattr(config, "BOT_TOKEN", "12:fixture")
    monkeypatch.setattr(mini_app_api, "_get_uid",
                        lambda r: int(r.headers.get("X-Fixture-Owner", "0")) or None)
    rows = {(42, 7): {"type": "channel"}, (-52, 7): {"type": "group"},
            (-1000000000123, 7): {"type": "supergroup"}}
    reader = AsyncMock(side_effect=lambda _, sql, ch, owner: rows.get((ch, owner)))
    monkeypatch.setattr(mini_app_api, "_safe_fetchrow", reader)
    provider = AsyncMock(return_value=b"\xff\xd8\xfffixture")
    monkeypatch.setattr(channels, "_telegram_channel_thumbnail", provider)
    app = web.Application()
    channels.setup_routes(app, None)
    async with TestClient(TestServer(app)) as client:
        a = "/api/miniapp/channel/42/avatar"
        auth = {"X-Fixture-Owner": "7"}
        assert (await client.get(a)).status == 401
        assert (await client.get(a, headers={"X-Fixture-Owner": "8"})).status == 404
        assert (await client.get("/api/miniapp/channel/999/avatar", headers=auth)).status == 404
        assert provider.await_count == 0
        for raw, expected in [(42,-1000000000042),(-52,-52),(-1000000000123,-1000000000123)]:
            r = await client.get(f"/api/miniapp/channel/{raw}/avatar", headers=auth)
            assert r.status == 200 and (await r.json())["avatar"]
            assert r.headers["Cache-Control"] == "private, no-store"
            assert provider.await_args.args == ("12:fixture", expected)
        rows.pop((42,7))
        assert (await client.get(a, headers=auth)).status == 404
        assert provider.await_count == 3
    assert all("owner_id=$2" in c.args[1] and "is_admin IS TRUE" in c.args[1] for c in reader.await_args_list)


@pytest.mark.asyncio
async def test_chat_photo_cannot_use_mismatched_peer_or_kind(monkeypatch):
    fetch = AsyncMock(return_value=b"fixture")
    monkeypatch.setattr(mini_app_bots, "_telegram_thumbnail_file", fetch)
    response = {"ok": True, "result": {"id": -41, "type": "group", "photo": {"small_file_id": "exact"}}}
    query = AsyncMock(return_value=response)
    monkeypatch.setattr(bot_api, "_call", query)
    assert await channels._telegram_channel_thumbnail("12:fixture", -42) is None
    response["result"]["id"] = -42
    response["result"]["type"] = "private"
    assert await channels._telegram_channel_thumbnail("12:fixture", -42) is None
    fetch.assert_not_awaited()
    response["result"]["type"] = "group"
    assert await channels._telegram_channel_thumbnail("12:fixture", -42) == b"fixture"
    assert fetch.await_args.args[1:] == ("12:fixture", "exact")
    assert all(c.args[2] == "getChat" and c.kwargs == {"chat_id": -42} for c in query.await_args_list)


@pytest.mark.parametrize(("raw","kind"), [(-42,"channel"),(-1000000000012,"group"),(12,"unknown"),(0,"chat")])
def test_unproven_chat_identity_does_not_guess(raw,kind):
    assert channels._channel_photo_peer(raw,kind) is None
