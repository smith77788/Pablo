"""Prove that a blocked preview does not enter the operation queue."""
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_networks, network_builder, operation_bus
from services.mini_app_auth import make_token


@pytest.mark.asyncio
@pytest.mark.parametrize("pilot", [False, True])
async def test_signed_api_does_not_queue_a_missing_bot(monkeypatch, pilot):
    from services import mini_app_api
    token = "1:synthetic-local-network-preview"
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: 38 if req.headers.get("Authorization") ==
                        "Bearer " + make_token(38, token) else None)
    calls = []

    async def detail(pool, uid, nid):
        assert (uid, nid) == (38, 7)
        return {"nodes":[{"id":1,"node_type":"channel","label":"Новости","ref_id":None},
                         {"id":2,"node_type":"bot","label":"Помощник","ref_id":None}],
                "edges":[{"source_node_id":2,"target_node_id":1,"edge_type":"admin"}]}

    async def submit(*args, **kwargs):
        calls.append((args, kwargs))
        return 10

    monkeypatch.setattr(network_builder, "get_instance_detail", detail)
    monkeypatch.setattr(network_builder, "project_pilot_enabled", lambda _: pilot)
    monkeypatch.setattr(operation_bus, "submit", submit)
    app = web.Application()
    mini_app_networks.setup_routes(app, None)
    auth = {"Authorization":"Bearer "+make_token(38,token)}
    async with TestClient(TestServer(app)) as c:
        p=await c.get("/api/miniapp/networks/7/deploy_plan", headers=auth)
        assert p.status == 200
        plan=await p.json()
        assert not plan["ready"] and not plan.get("approval")
        assert plan["create"] == 1 and plan["wire"] == 0
        assert {b["code"] for b in plan["blockers"]} == {"missing_bot_binding", "blocked_edge"}
        q=await c.post("/api/miniapp/networks/7/deploy", headers=auth, json={})
        assert q.status == 400
    assert calls == []
