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
    # Токен один на весь тест: make_token кладёт в токен секунду выдачи, и
    # второй вызов на границе секунды давал другую строку — ложный 401.
    auth = {"Authorization": "Bearer " + make_token(38, token)}
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: 38 if req.headers.get("Authorization") ==
                        auth["Authorization"] else None)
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


@pytest.mark.asyncio
async def test_blocked_retry_can_only_recover_exact_previously_queued_operation(monkeypatch):
    from services import channel_change_approval as approval, mini_app_api

    token = "1:synthetic-request-replay"
    auth = {"Authorization": "Bearer " + make_token(38, token)}
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: 38 if req.headers.get("Authorization") == auth["Authorization"] else None)
    monkeypatch.setenv("BOT_TOKEN", token)
    monkeypatch.setattr(network_builder, "project_pilot_enabled", lambda _: True)

    state = {"nodes": [{"id":1, "node_type":"channel", "label":"Новости", "ref_id":None,
                        "status":"creation_unconfirmed"}], "edges":[]}

    async def detail(pool, uid, nid):
        assert (uid, nid) == (38, 7)
        return state

    async def account(pool, uid, aid):
        assert (uid, aid) == (38, 12)
        return {"id": aid}

    monkeypatch.setattr(network_builder, "get_instance_detail", detail)
    monkeypatch.setattr(network_builder, "deployment_account", account)
    approved = approval.issue_deployment(38, {"instance_id":7, "account_id":12,
                                               "topology_digest":network_builder.deployment_topology_digest(state)})
    submit_calls = []

    async def submit(*args, **kwargs):
        submit_calls.append(args)
        raise AssertionError("blocked plan must never enter the queue")

    monkeypatch.setattr(operation_bus, "submit", submit)

    class Pool:
        existing = False

        async def fetchval(self, sql, uid, instance, digest):
            import hashlib

            assert (uid, instance, digest) == (38, "7", hashlib.sha256(approved.encode()).hexdigest())
            assert "owner_id=$1" in sql and "params->>'approval_digest'=$3" in sql
            return 71 if self.existing else None

    pool = Pool()
    app = web.Application()
    mini_app_networks.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as c:
        url = "/api/miniapp/networks/7/deploy"
        body = {"account_id":12, "approval":approved}
        assert (await c.post(url, json=body, headers=auth)).status == 400
        pool.existing = True
        r = await c.post(url, json=body, headers=auth)
        assert r.status == 200 and (await r.json()) == {"ok":True, "op_id":71, "operation_id":"71", "replay":True}
        assert (await c.post(url, json={**body, "approval":approved+"x"}, headers=auth)).status == 409
    assert submit_calls == []


@pytest.mark.asyncio
async def test_accepted_deployment_exposes_exact_browser_receipt(monkeypatch):
    from services import mini_app_api

    operation_id = 9007199254741007

    async def detail(_pool, owner, net):
        assert (owner, net) == (38, 7)
        return {"nodes": [{"id": 1, "node_type": "channel", "label": "News", "ref_id": None}], "edges": []}

    async def submit(_pool, owner, op_type, params, **kwargs):
        assert (owner, op_type, params["instance_id"]) == (38, "deploy_network", 7)
        assert kwargs["total_items"] == 1
        return operation_id

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: 38)
    monkeypatch.setattr(network_builder, "get_instance_detail", detail)
    monkeypatch.setattr(network_builder, "project_pilot_enabled", lambda _owner: False)
    monkeypatch.setattr(operation_bus, "submit", submit)
    app = web.Application()
    mini_app_networks.setup_routes(app, None)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/miniapp/networks/7/deploy", json={})
        assert response.status == 200
        result = await response.json()
        assert result["operation_id"] == str(operation_id) and result["op_id"] == operation_id
