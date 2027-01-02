from __future__ import annotations

import asyncio


def test_cloud_manifest_uses_bounded_owner_reads_and_preserves_unknown_health(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api, mini_app_cloud
    from services.mini_app_auth import make_token

    key = "1:synthetic-cloud-manifest"
    path = "/api/miniapp/cloud/files"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    uid = 71
    headers = {"Authorization": "Bearer " + make_token(uid, key)}

    class Fixture:
        def __init__(self):
            self.calls = []
            self.health = True
            self.manifest = True

        async def fetch(self, _query, owner, *args):
            assert owner == uid
            self.calls.append(args)
            if len(args) == 2:
                if not self.manifest:
                    raise TimeoutError("fixture manifest")
                return [{"total": 2, "id": None}] if args[1] else [
                    {"total": 2, "id": 98, "name": "A"}, {"total": 2, "id": 97, "name": "B"}]
            assert args == ([98, 97],)
            if not self.health:
                raise TimeoutError("fixture health")
            return [{"id": 98, "min_live": 0}, {"id": 97, "min_live": 3}]

    async def go():
        pool = Fixture()
        app = web.Application()
        mini_app_cloud.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            r = await client.get(path)
            assert r.status == 401 and pool.calls == []
            r = await client.get(path, headers=headers)
            assert r.status == 200
            page = await r.json()
            assert page["total"] == 2
            assert pool.calls == [(200, 0), ([98, 97],)]
            assert [f["min_replicas"] for f in page["files"]] == [0, 3]
            r = await client.get(path, headers=headers, params={"offset": "2"})
            assert r.status == 200 and len(pool.calls) == 3
            assert (await r.json())["files"] == []
            pool.health = False
            r = await client.get(path, headers=headers)
            assert r.status == 200 and len(pool.calls) == 5
            assert [f["min_replicas"] for f in (await r.json())["files"]] == [None, None]
            pool.manifest = False
            r = await client.get(path, headers=headers)
            # Хранилище не ответило (фикстура бросает TimeoutError) — это 503,
            # а не 500: ручка переведена на services/owner_reason, который
            # отличает «сервис не ответил, повтор имеет смысл» от «ошибка в
            # нас». Прежде здесь стояла немая пятисотка на любой сбой.
            assert r.status == 503 and len(pool.calls) == 6
            failed = await r.json()
            assert failed.get("code") and failed.get("error"), (
                "сбой вернулся без причины — экран снова скажет «Повторите позже»")

    asyncio.run(go())
