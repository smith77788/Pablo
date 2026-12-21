"""Owner-scoped signed layout receipts against disposable PostgreSQL."""
import asyncio
import os
from urllib.parse import urlsplit

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_module_layout as layout

DSN = os.getenv("INFRAGRAM_TEST_DSN")
P = "/api/miniapp/module-layout/dashboard_analytics"
TOKEN = "1:synthetic-layout-only"
OWNER = 867391015


@pytest.mark.asyncio
async def test_personal_page_layout_uses_signed_owner_and_compare_and_swap(monkeypatch):
    if not DSN:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import mini_app_api
    from services.mini_app_auth import make_token, make_url_ticket

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: TOKEN)
    this = {"Authorization": "Bearer " + make_token(OWNER, TOKEN)}
    other = {"Authorization": "Bearer " + make_token(OWNER + 1, TOKEN)}
    default = list(layout.DEFAULTS["dashboard_analytics"])
    async with asyncpg.create_pool(DSN, min_size=2, max_size=4) as pool:
        app = web.Application()
        layout.setup_routes(app, pool, mini_app_api._get_uid)
        try:
            async with TestClient(TestServer(app)) as c:
                assert (await c.get(P)).status == 401
                ticket = make_url_ticket(OWNER, TOKEN, P, sid="fixture-module-layout")
                assert (await c.get(P, params={"ticket": ticket})).status == 401
                assert (await c.get(P, params={"ticket": ticket},
                                    headers={"Authorization": "Bearer invalid"})).status == 401
                assert (await c.put(P, json={})).status == 401
                assert (await c.get(P + "_fake", headers=this)).status == 404
                response = await c.get(P, headers=this)
                assert response.headers["Cache-Control"] == "private, no-store"
                assert await response.json() == {"revision": 0, "blocks": default}
                for bad in (
                    {"revision": True, "blocks": []}, {"revision": -1, "blocks": []},
                    {"revision": 1 << 53, "blocks": []},
                    {"revision": 0, "blocks": ["coverage", "coverage"]},
                    {"revision": 0, "blocks": ["resource_farm:send"]},
                    {"revision": 0, "blocks": [{"html": "fixture"}]},
                    {"revision": 0, "blocks": [], "owner_id": OWNER + 1},
                ):
                    assert (await c.put(P, json=bad, headers=this)).status == 400
                assert (await c.put(P, data=b" " * (layout.MAX_BODY + 1), headers=this)).status == 413
                assert (await c.put(P, data=b"{", headers=this)).status == 400

                async def put(revision, blocks):
                    return await c.put(P, headers=this, json={"revision": revision, "blocks": blocks})

                a, b = await asyncio.gather(put(0, ["coverage", "trends"]), put(0, ["top"]))
                assert sorted((a.status, b.status)) == [200, 409]
                winner = await (a if a.status == 200 else b).json()
                assert winner["revision"] == 1
                assert await (await c.get(P, headers=this)).json() == winner
                assert await (await c.get(P + "?owner_id=" + str(OWNER), headers=other)).json() == {
                    "revision": 0, "blocks": default,
                }
                assert await (await put(1, [])).json() == {"revision": 2, "blocks": []}
                assert await (await put(2, None)).json() == {"revision": 3, "blocks": default}
                assert (await put(0, ["top"])).status == 409
                assert (await put(2, ["activity"])).status == 409
                assert await (await c.get(P, headers=this)).json() == {"revision": 3, "blocks": default}
                audience = "/api/miniapp/module-layout/audience_segments"
                default_audience = ["aud_overview", "aud_segments", "aud_insights"]
                initial_audience = await c.get(audience, headers=this)
                assert initial_audience.status == 200
                assert await initial_audience.json() == {"revision": 0, "blocks": default_audience}
                assert (await c.put(audience, headers=this, json={
                    "revision": 0, "blocks": ["trends"],
                })).status == 400
                assert await (await c.put(audience, headers=this, json={
                    "revision": 0, "blocks": ["aud_guide"],
                })).json() == {"revision": 1, "blocks": ["aud_guide"]}
                assert (await put(3, ["aud_guide"])).status == 400
                assert await (await c.put(audience, headers=this, json={
                    "revision": 1, "blocks": None,
                })).json() == {"revision": 2, "blocks": default_audience}
                assert await (await c.get(P, headers=this)).json() == {"revision": 3, "blocks": default}
                assert await pool.fetchval(
                    "SELECT count(*) FROM miniapp_module_layouts WHERE owner_id=$1", OWNER + 1
                ) == 0
        finally:
            await pool.execute("DELETE FROM miniapp_module_layouts WHERE owner_id=ANY($1::bigint[])", [OWNER, OWNER+1])


@pytest.mark.asyncio
async def test_layout_json_body_survives_full_miniapp_middleware(monkeypatch):
    if not DSN:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import mini_app_api
    from services.mini_app_auth import make_token

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: TOKEN)
    auth = {"Authorization": "Bearer " + make_token(OWNER, TOKEN)}
    other = {"Authorization": "Bearer " + make_token(OWNER + 1, TOKEN)}
    async with asyncpg.create_pool(DSN, min_size=2, max_size=4) as pool:
        app = web.Application()
        mini_app_api.setup_routes(app, pool)
        app.on_startup.clear()  # test fixture handles migrations; no background tasks
        try:
            async with TestClient(TestServer(app)) as c:
                body = {"revision": 0, "blocks": ["coverage", "trends"]}
                assert (await c.put(P, json=body)).status == 401
                saved = await c.put(P, headers=auth, json=body)
                result = await saved.json()
                assert saved.status == 200, result
                assert result == {"revision": 1, "blocks": body["blocks"]}
                assert (await c.put(P, headers=auth, json=body)).status == 409
                assert (await c.put(P, headers=auth, json=[])).status == 400
                assert (await c.put(P, headers=auth, json={"revision": 1 << 63, "blocks": []})).status == 400
                assert (await c.put(P, headers=auth, json={"revision": 1, "blocks": ["\x00"]})).status == 400

                async def stream(parts):
                    for chunk in parts:
                        yield chunk

                headers = {**auth, "Content-Type": "application/json"}
                raw = b'{"revision":1,"blocks":[]}'
                padded = raw + b" " * (layout.MAX_BODY - len(raw))
                oversized = await c.put(P, headers=headers, data=stream([padded, b" "]))
                assert oversized.status == 413
                assert await (await c.get(P, headers=auth)).json() == result
                boundary = await c.put(P, headers=headers, data=stream([raw, padded[len(raw):]]))
                assert boundary.status == 200
                assert await boundary.json() == {"revision": 2, "blocks": []}
                assert (await c.put(P, headers=other, json={"revision": 2, "blocks": ["top"]})).status == 409
                assert await (await c.get(P, headers=auth)).json() == {"revision": 2, "blocks": []}
                assert await (await c.get(P, headers=other)).json() == {
                    "revision": 0, "blocks": list(layout.DEFAULTS["dashboard_analytics"]),
                }
        finally:
            await pool.execute("DELETE FROM miniapp_module_layouts WHERE owner_id=$1", OWNER)


@pytest.mark.asyncio
async def test_signed_bot_layout_stays_personal_and_cannot_select_other_blocks(monkeypatch):
    if not DSN:
        pytest.skip("disposable PostgreSQL required")
    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    from services import mini_app_api
    from services.mini_app_auth import make_token

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: TOKEN)
    owner, outsider = OWNER + 92, OWNER + 93
    auth = {"Authorization": "Bearer " + make_token(owner, TOKEN)}
    other = {"Authorization": "Bearer " + make_token(outsider, TOKEN)}
    route = "/api/miniapp/module-layout/bot_detail_kpis"
    defaults = ["bot_active_subscribers", "bot_total_subscribers", "bot_active_funnels", "bot_auto_replies"]
    async with asyncpg.create_pool(DSN, min_size=2, max_size=4) as pool:
        app = web.Application()
        mini_app_api.setup_routes(app, pool)
        app.on_startup.clear()
        try:
            async with TestClient(TestServer(app)) as c:
                assert (await c.get(route)).status == 401
                assert await (await c.get(route, headers=auth)).json() == {"revision": 0, "blocks": defaults}
                for bad in (["aud_guide"], ["top"], [defaults[0], defaults[0]], [{"html": "<p>test</p>"}]):
                    assert (await c.put(route, headers=auth, json={"revision": 0, "blocks": bad})).status == 400
                saved = {"revision": 1, "blocks": defaults[1::-1]}
                assert await (await c.put(route, headers=auth, json={
                    "revision": 0, "blocks": saved["blocks"],
                })).json() == saved
                assert (await c.put(route, headers=other, json={"revision": 1, "blocks": []})).status == 409
                assert await (await c.get(route, headers=other)).json() == {"revision": 0, "blocks": defaults}
                assert await (await c.get(route, headers=auth)).json() == saved
                assert await (await c.get(P, headers=auth)).json() == {
                    "revision": 0, "blocks": list(layout.DEFAULTS["dashboard_analytics"]),
                }
                assert await (await c.put(route, headers=auth, json={"revision": 1, "blocks": []})).json() == {
                    "revision": 2, "blocks": [],
                }
                assert await (await c.put(route, headers=auth, json={"revision": 2, "blocks": None})).json() == {
                    "revision": 3, "blocks": defaults,
                }
        finally:
            await pool.execute("DELETE FROM miniapp_module_layouts WHERE owner_id=ANY($1::bigint[])", [owner, outsider])
