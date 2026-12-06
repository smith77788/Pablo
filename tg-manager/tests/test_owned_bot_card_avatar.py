import base64
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_bots


@pytest.mark.asyncio
async def test_thumbnail_auth_precedes_cache_and_provider(monkeypatch):
    uid = lambda r: int(r.headers["X-Fixture-Owner"]) if "X-Fixture-Owner" in r.headers else None
    monkeypatch.setattr(mini_app_api, "_get_uid", uid)
    read = AsyncMock(side_effect=lambda _, sql, bot, owner:
        {"username": "fixture_bot", "token": "12:" + "fixture"} if (bot, owner) == (12, 7) else None)
    monkeypatch.setattr(mini_app_api, "_safe_fetchrow", read)
    provider = AsyncMock(return_value=b"\xff\xd8\xfffixture")
    monkeypatch.setattr(mini_app_bots, "_telegram_bot_thumbnail", provider)
    app = web.Application()
    mini_app_bots.setup_routes(app, None)
    route = "/api/miniapp/bot/12/avatar"
    async with TestClient(TestServer(app)) as client:
        assert (await client.get(route)).status == 401
        assert (await client.get(route, headers={"X-Fixture-Owner": "8"})).status == 404
        first = await client.get(route, headers={"X-Fixture-Owner": "7"})
        assert await first.json() == {"avatar": base64.b64encode(provider.return_value).decode()}
        assert "no-store" in first.headers["Cache-Control"]
        assert (await client.get(route, headers={"X-Fixture-Owner": "8"})).status == 404
        assert (await client.get(route, headers={"X-Fixture-Owner": "7"})).status == 200
    assert provider.await_count == 1
    assert all("added_by=$2" in call.args[1] for call in read.await_args_list)


@pytest.mark.asyncio
async def test_thumbnail_uses_smallest_size_and_never_follows_redirect(monkeypatch):
    from services import bot_api

    class Content:
        async def iter_chunked(self, size):
            yield b"\xff\xd8\xff"
            yield b"fixture"

    class Response:
        status = 200
        content_length = None
        content = Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    class Session(Response):
        request = None

        def get(self, url, **kw):
            self.request = (url, kw)
            return Response()

    async def call(session, token, method, **kw):
        if method == "getUserProfilePhotos":
            assert kw == {"user_id": 12, "limit": 1}
            return {"ok": True, "result": {"photos": [[
                {"width": 512, "height": 512, "file_id": "large"},
                {"width": 80, "height": 80, "file_id": "small"},
            ]]}}
        assert (method, kw) == ("getFile", {"file_id": "small"})
        return {"ok": True, "result": {"file_path": "photos/file_0.jpg"}}

    sess = Session()
    monkeypatch.setattr(bot_api, "_call", call)
    monkeypatch.setattr(mini_app_bots.aiohttp, "ClientSession", lambda: sess)
    assert await mini_app_bots._telegram_bot_thumbnail("12:" + "fixture", 12) == b"\xff\xd8\xfffixture"
    assert sess.request == ("https://api.telegram.org/file/bot12:fixture/photos/file_0.jpg", {"allow_redirects": False})


def test_compact_bot_card_browser_fixture():
    import os
    from pathlib import Path
    import shutil
    import subprocess

    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", "deploy/scripts/check_compact_bot_cards_dom.mjs"], cwd=root,
                            capture_output=True, text=True, timeout=80, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
