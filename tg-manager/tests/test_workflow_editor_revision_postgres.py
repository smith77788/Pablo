"""An editor's old step numbers must never be applied to a different draft."""
import asyncio
import json
import os

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.mini_app_auth import make_token

DSN = os.getenv("INFRAGRAM_TEST_DSN")
BASELINE = os.getenv("WORKFLOW_EDIT_BASELINE") == "1"
OWNER, OTHER = 6704501, 6704502
pytestmark = pytest.mark.skipif(not DSN, reason="needs PostgreSQL")


def test_stale_workflow_writes_leave_new_draft_and_live_steps_intact(monkeypatch):
    from services import mini_app_api
    secret = "1:synthetic-workflow-revision"
    monkeypatch.setenv("BOT_TOKEN", secret)

    async def run():
        async with asyncpg.create_pool(DSN, min_size=2, max_size=10) as pool:
            initial = [{"type":"message","text":x} for x in ("Первый","Второй","Третий")]
            initial[0]["buttons"] = [{"text":"Переход","goto":3}]
            wid = await pool.fetchval(
                """INSERT INTO workflow_definitions(owner_id,name,is_active,steps)
                   VALUES($1,'Fixture',TRUE,$2::jsonb) RETURNING id""", OWNER, json.dumps(initial))
            app = web.Application()
            mini_app_api.setup_routes(app,pool)
            base = f"/api/miniapp/workflows/{wid}"
            async with TestClient(TestServer(app)) as client:
                async def req(method, path="", revision=None, payload=None, owner=OWNER):
                    headers = {"Authorization": "Bearer "+make_token(owner,secret)} if owner else {}
                    if revision is not None:
                        headers["If-Match"] = revision
                    async with client.request(method,base+path,headers=headers,json=payload) as response:
                        return response.status,await response.json()

                async def snapshot():
                    code, data = await req("GET")
                    assert code == 200
                    return data

                source = await snapshot()
                revision = source.get("edit_revision", '"baseline"')
                moved = await req("POST","/steps/2/move",revision,{"to":0})
                assert moved[0]==200 and moved[1]["draft"]
                after = await snapshot()
                assert [s["text"] for s in after["steps"]] == ["Третий","Первый","Второй"]
                assert after["steps"][1]["buttons"][0]["goto"] == 1
                assert after["published_steps"] == initial
                stale = await req("PUT","/steps/0",revision,{"type":"message","text":"Правка первого"})
                if BASELINE:
                    assert stale[0]==200
                    assert [s["text"] for s in (await snapshot())["steps"]]==["Правка первого","Первый","Второй"]
                    print("baseline: stale edit of first overwrote third, HTTP 200")
                    return

                assert stale[0]==412
                current = after["edit_revision"]
                assert current != revision
                for method,path,payload in (
                    ("DELETE","/steps/0",None),
                    ("POST","/steps/0/move",{"to":2}),
                    ("POST","/steps",{"type":"message","text":"Новый"}),
                    ("POST","/discard_draft",{}),
                    ("POST","/publish",{}),
                ):
                    assert (await req(method,path,revision,payload))[0]==412
                assert (await req("DELETE","/steps/0",current,owner=OTHER))[0]==404
                assert (await req("POST","/publish",current,{},owner=None))[0]==401
                assert (await snapshot())["steps"]==after["steps"]

                # The row lock makes the freshly read revision single-use
                # for content-changing actions even with concurrent clients.
                results = await asyncio.gather(*(
                    req("POST","/steps",current,{"type":"message","text":f"Новый {i}"})
                    for i in range(12)))
                assert sorted(status for status,_ in results) == [200]+[412]*11
                edited=await snapshot()
                assert len(edited["steps"]) == 4 and edited["published_steps"]==initial
                assert (await req("POST","/publish",current,{}))[0]==412
                latest=edited["edit_revision"]
                published=await req("POST","/publish",latest,{})
                assert published[0]==200 and published[1]["steps_version"]==2
                after_publish=await snapshot()
                assert not after_publish["draft"] and after_publish["published_steps"]==edited["steps"]
                assert (await req("POST","/publish",latest,{}))[0]==412
                assert (await req("POST","/steps",after_publish["edit_revision"],
                                  {"type":"message","text":"Отложить"}))[0]==200
                new_draft=await snapshot()
                assert (await req("POST","/discard_draft",new_draft["edit_revision"],{}))[0]==200
                assert (await snapshot())["published_steps"]==after_publish["published_steps"]
                assert await pool.fetchval("SELECT count(*) FROM workflow_runs WHERE workflow_id=$1",wid)==0
                print("6 stale action types blocked; 12 concurrent copies => 1 change; 0 workflow runs")
    asyncio.run(run())
