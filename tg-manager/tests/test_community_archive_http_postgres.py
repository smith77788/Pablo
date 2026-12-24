"""Owner-scoped upload, consent, pause and deletion on real Postgres; no external actions."""
import json
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer
from tests.test_community_builder_deploy_postgres import _run, community, pool, OWNER


def test_archive_http_workflow_and_foreign_access(pool, community, monkeypatch):
    from services import mini_app_api, mini_app_community_builder as routes
    from tests.test_community_brain_import_postgres import _export
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: int(req.headers.get("X-Test-Owner", 0)))
    monkeypatch.setenv("CB_ARCHIVE_UPLOAD_ENABLED", "1")
    cid = community["id"]
    root = f"/api/miniapp/cb/community/{cid}/brain/import"

    async def scenario():
        app = web.Application()
        routes.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            owner = {"X-Test-Owner": str(OWNER)}
            foreign = {"X-Test-Owner": str(OWNER + 1)}
            def form(consent=True, data=None):
                f = FormData()
                f.add_field("consent", "true" if consent else "false")
                f.add_field("file", json.dumps(_export() if data is None else data).encode(),
                            filename="result.json", content_type="application/json")
                return f
            assert (await client.post(root, data=form(), headers=foreign)).status == 404
            assert (await client.post(root, data=form(), headers={})).status == 401
            assert (await client.post(root, data=form(False), headers=owner)).status == 400
            assert (await client.post(root, data=form(data={}), headers=owner)).status == 400
            assert await pool.fetchval("SELECT count(*) FROM cb_brain_sources WHERE community_id=$1", cid) == 0
            monkeypatch.delenv("CB_ARCHIVE_UPLOAD_ENABLED", raising=False)
            assert (await client.post(root, data=form(), headers=owner)).status == 503
            assert await pool.fetchval("SELECT count(*) FROM cb_brain_sources WHERE community_id=$1", cid) == 0
            monkeypatch.setenv("CB_ARCHIVE_UPLOAD_ENABLED", "1")
            r = await client.post(root, data=form(), headers=owner)
            assert r.status == 200, await r.text()
            payload = await r.json()
            sid = payload["import"]["source_id"]
            assert payload["import"]["added"] == 6
            assert await pool.fetchval("SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL", sid) == 0
            r = await client.post(root, data=form(), headers=owner)
            assert (await r.json())["import"]["added"] == 0
            assert (await client.post(root + "/schedule", json={"consent": True}, headers=foreign)).status == 404
            assert (await client.post(root + "/schedule", json={}, headers=owner)).status == 400
            r = await client.post(root + "/schedule", json={"consent": True}, headers=owner)
            assert r.status == 200, await r.text()
            assert await pool.fetchval("SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL", sid) == 6
            agent = await pool.fetchrow("SELECT enabled,autonomy,last_run_at FROM cb_agents WHERE community_id=$1 AND agent_key='knowledge_curator'", cid)
            assert agent["enabled"] and agent["autonomy"] == "review" and agent["last_run_at"] is None
            r = await client.post(root + "/schedule", json={"pause": True}, headers=owner)
            assert r.status == 200
            assert await pool.fetchval("SELECT count(*) FROM cb_brain_imported WHERE source_id=$1 AND processed_at IS NULL", sid) == 0
            assert (await client.delete(root + "/" + str(sid), headers=foreign)).status == 404
            assert (await client.delete(root + "/" + str(sid), headers=owner)).status == 200
            assert not await pool.fetchval("SELECT id FROM cb_brain_sources WHERE id=$1", sid)
            assert (await client.delete(root + "/" + str(sid), headers=owner)).status == 404
    _run(scenario())


def test_generic_settings_update_cannot_restore_revoked_source(pool, community, monkeypatch):
    import asyncio
    from services import mini_app_api, mini_app_community_builder as routes, community_ai as ai, community_builder as cb
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: int(req.headers.get("X-Test-Owner", 0)))
    cid = community["id"]
    root = f"/api/miniapp/cb/community/{cid}"
    _run(ai.save_settings(pool, cid, ai.clean_settings({"knowledge_feeds":["aiogram"]}, {})))
    original = cb.get_community

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        blocked = False
        async def read(*args, **kwargs):
            nonlocal blocked
            value = await original(*args, **kwargs)
            if not blocked:
                blocked = True
                entered.set()
                await release.wait()
            return value
        monkeypatch.setattr(cb, "get_community", read)
        app = web.Application()
        routes.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            owner = {"X-Test-Owner": str(OWNER)}
            updating = asyncio.create_task(client.put(root+"/ai/settings", json={"tone":"Новый тон"}, headers=owner))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                r = await client.post(root+"/brain/sections", json={"knowledge_feeds":[]}, headers=owner)
                assert r.status == 200
            finally:
                release.set()
            assert (await updating).status == 200
            fresh = await original(pool, OWNER, cid)
            s = ai.merge_settings(fresh["ai_settings"])
            assert s["knowledge_feeds"] == []
            assert s["tone"] == "Новый тон"
            # Generic route must not grant consent even if caller includes it.
            r = await client.put(root+"/ai/settings", json={"knowledge_feeds":["aiogram"]}, headers=owner)
            assert r.status == 200
            assert ai.merge_settings((await original(pool, OWNER,cid))["ai_settings"])["knowledge_feeds"] == []
    _run(scenario())
