"""Cover generation is unavailable before touching a private draft or any transport."""
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import community_ai, community_cover, mini_app_api
from services import mini_app_community_builder as routes


class OwnerGateOnly:
    def __init__(self):
        self.gates = []

    async def fetchval(self, sql, cid, uid):
        assert "SELECT 1 FROM cb_communities WHERE id=$1 AND owner_id=$2" in sql
        self.gates.append((cid, uid))
        return int(cid == 42 and uid == 7)

    async def fetchrow(self, *_args, **_kwargs):
        raise AssertionError("private draft or community read")

    async def execute(self, *_args, **_kwargs):
        raise AssertionError("unexpected write")


def test_redraw_privacy_before_read_and_authenticated_route(monkeypatch):
    pool = OwnerGateOnly()
    calls = []

    async def forbidden(*_args, **_kwargs):
        calls.append(True)
        raise AssertionError("cover generation reached")

    monkeypatch.setattr(community_cover, "make_cover", forbidden)
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: int(req.headers.get("X-Test-Owner", 0)))

    async def scenario():
        result = await community_ai.redraw_cover(pool, {"id": 42, "owner_id": 7}, 9)
        assert "локальная модель" in result["error"]
        assert not pool.gates
        app = web.Application()
        routes.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            path = "/api/miniapp/cb/community/42/ai/draft/9/cover"
            assert (await client.post(path)).status == 401
            assert (await client.post(path, headers={"X-Test-Owner": "8"})).status == 404
            assert (await client.post(path.replace("/42/", "/43/"), headers={"X-Test-Owner": "7"})).status == 404
            r = await client.post(path, headers={"X-Test-Owner": "7"})
            assert r.status == 503, await r.text()
            payload = await r.json()
            assert "локальная модель" in payload["error"]
            assert payload.get("ok") is not True
        assert pool.gates == [(42, 8), (43, 7), (42, 7)]
        assert calls == []

    asyncio.run(scenario())
