"""HTTP route: explicit preview, confirm, owner scope, metadata-only result."""
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from tests.test_community_builder_deploy_postgres import _run, community, pool, OWNER


def test_catalog_http_owner_preview_and_commit(pool, community, monkeypatch):
    from services import mini_app_api, mini_app_community_builder as routes
    from services import mini_app_auth as auth, owner_sessions
    key = "catalog-only-synthetic-signing-key-32"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    sid = "catalog-synthetic-session"
    owner_sessions._REVOKED.discard(sid)
    cid = community["id"]
    path = f"/api/miniapp/cb/community/{cid}/brain/source-catalog"
    text = "https://example.com — Медиа\nhttps://t.me/example_channel — Канал"

    async def scenario():
        app = web.Application()
        routes.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            owner = {"Authorization": "Bearer " + auth.make_token(OWNER, key, sid=sid)}
            other = {"Authorization": "Bearer " + auth.make_token(OWNER+1, key, sid="catalog-other-session")}
            assert (await client.get(path, headers=other)).status == 404
            assert (await client.post(path+"/preview", json={"text":text}, headers=other)).status == 404
            assert (await client.post(path+"/preview", json={"text":text})).status == 401
            r = await client.post(path+"/preview", json={"text":text}, headers=owner)
            assert r.status==200, await r.text()
            p = await r.json()
            assert p["ok"] is True and len(p["items"])==2 and p["fingerprint"]
            assert (await (await client.get(path,headers=owner)).json())["items"]==[]
            data={"text":text,"fingerprint":p["fingerprint"],"confirmed":True}
            assert (await client.post(path, json={**data,"confirmed":False},headers=owner)).status==400
            assert (await client.post(path, json={**data,"text":text+"\nhttps://example.org/"},headers=owner)).status==400
            assert (await client.post(path,json=data,headers=other)).status==404
            r=await client.post(path,json=data,headers=owner)
            assert r.status==200, await r.text()
            assert (await r.json())["added"]==2
            assert (await (await client.post(path,json=data,headers=owner)).json())["added"]==0
            got=(await (await client.get(path,headers=owner)).json())["items"]
            assert len(got)==2 and all(x["studied"] is False for x in got)
            assert await pool.fetchval("SELECT count(*) FROM cb_kb_articles WHERE community_id=$1",cid)==0
            owner_sessions._REVOKED.add(sid)
            try:
                assert (await client.get(path, headers=owner)).status==401
                assert (await client.post(path,json=data,headers=owner)).status==401
            finally:
                owner_sessions._REVOKED.discard(sid)
    _run(scenario())
