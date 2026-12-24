"""Signed owner, consent gate, minimal request, preview-only route."""
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from tests.test_community_builder_deploy_postgres import _run, community, pool, OWNER


def test_title_preview_does_not_mutate_and_checks_owner(pool,community,monkeypatch):
    from services import mini_app_api as api, mini_app_community_builder as routes, mini_app_auth as auth, owner_sessions
    from services import community_translate as ctr
    key="title-translation-synthetic-key-not-real"
    monkeypatch.setattr(api,"_bot_token",lambda:key)
    calls=[]
    original=ctr.translate_titles_ru
    async def fake(*a,**k):
        calls.append(a)
        async def provider(prompt,**kwargs): return '{"titles":["Общий чат"]}'
        return await original(*a,complete=provider,**k)
    monkeypatch.setattr(ctr,"translate_titles_ru",fake)
    cid=community["id"]
    path=f"/api/miniapp/cb/community/{cid}/translate"
    payload={"mode":"titles_ru","consent_ai":True,"items":[{"key":"general","title":"General chat"}]}
    sid="title-preview-synthetic"
    async def scenario():
        app=web.Application(); routes.setup_routes(app,pool)
        before=await pool.fetchrow("SELECT config,title,updated_at FROM cb_communities WHERE id=$1",cid)
        owner={"Authorization":"Bearer "+auth.make_token(OWNER,key,sid=sid)}
        other={"Authorization":"Bearer "+auth.make_token(OWNER+1,key,sid="title-other")}
        async with TestClient(TestServer(app)) as client:
            assert (await client.post(path,json=payload)).status==401
            assert (await client.post(path,json=payload,headers=other)).status==404
            assert (await client.post(path,json={**payload,"consent_ai":False},headers=owner)).status==400
            assert (await client.post(path,json={**payload,"config":{"rules":"private"}},headers=owner)).status==400
            assert not calls
            r=await client.post(path,json=payload,headers=owner)
            assert r.status==200,await r.text()
            assert (await r.json())=={"ok":True,"items":[{"key":"general","before":"General chat","after":"Общий чат"}]}
            assert calls==[(OWNER,payload["items"])]
            owner_sessions._REVOKED.add(sid)
            try:
                assert (await client.post(path,json=payload,headers=owner)).status==401
            finally:
                owner_sessions._REVOKED.discard(sid)
        after=await pool.fetchrow("SELECT config,title,updated_at FROM cb_communities WHERE id=$1",cid)
        assert dict(before)==dict(after)
        assert len(calls)==1
    _run(scenario())
