"""Separate local catalogue route and boot budget."""
import gzip
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_find, miniapp_minify

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio
async def test_owned_catalog_signed_scope_and_error(monkeypatch):
    async def query(_pool, uid, q, exact, state, offset):
        assert (uid, q, exact, state, offset) == (301,"helper",True,"paused",30)
        return [{"id":"9007199254741001","title":"Бот","username":"helper","extra_username":None,
                 "is_active":False,"total":31,"token":"do not include"}]
    monkeypatch.setattr(mini_app_api,"_get_uid",lambda r:301 if r.headers.get("Authorization")=="Fixture" else None)
    monkeypatch.setattr(mini_app_find,"find_owned_bots",query)
    app=web.Application()
    mini_app_find.setup_routes(app,None)
    path="/api/miniapp/find?scope=own_bots&q=%40helper&state=paused&exact=1&offset=30"
    async with TestClient(TestServer(app)) as c:
        denied=await c.get(path)
        assert denied.status==401
        response=await c.get(path,headers={"Authorization":"Fixture"})
        assert response.headers["Cache-Control"]=="private, no-store"
        data=await response.json()
        assert data["items"][0]["id"]=="9007199254741001"
        assert "token" not in data["items"][0]
        assert not data["page"]["has_more"]


def test_bot_lookup_asset_is_small_and_on_demand():
    main=(ROOT/"mini_app/index.html").read_text()
    launcher=(ROOT/"mini_app/screens/bots_list.js").read_text()
    module=(ROOT/"mini_app/bot_catalog_search.js").read_text()
    assert "bot_catalog_search.js" not in main
    assert "import('/miniapp/bot_catalog_search.js'" in launcher
    assert len(gzip.compress(miniapp_minify.strip_js(module).encode(),6)) < 4096
    assert "connect_discovered" not in module and "scan_fleet" not in module
