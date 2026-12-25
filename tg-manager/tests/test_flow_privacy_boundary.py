"""Synthetic receipts: raw operation labels/errors never become flow export."""
import asyncio
import json

import pytest
from services import flow_runtime as fr


def test_operation_context_does_not_copy_private_fields():
    op = {"id": 7, "op_type": "mass_invite", "status": "failed",
          "label": "PRIVATE_LABEL_SENTINEL", "error_msg": "PRIVATE_ERROR_SENTINEL",
          "total_items": 5, "done_items": 2}
    ctx = fr.operation_ctx(op)
    assert "PRIVATE_" not in json.dumps(ctx)
    assert ctx["event"]["status_ru"] == "с ошибкой"
    assert ctx["event"]["done"] == 2 and ctx["event"]["total"] == 5


def test_legacy_operation_run_never_renders_or_dispatches(monkeypatch):
    from services import flow_engine as fe

    def forbidden(*args, **kwargs):
        raise AssertionError("private legacy data was rendered")

    monkeypatch.setattr(fe, "render", forbidden)
    run = {"id": 1, "owner_id": 5, "flow_id": 9, "trigger_kind": "operation"}
    ctx = fr.initial_ctx("operation.finished", {"error": "PRIVATE_ERROR"})
    for t in ("act.notify", "act.message", "act.deal", "act.broadcast", "act.http", "logic.set"):
        node = {"id": "x", "type": t, "params": {"text": "{{event.error}}"}}
        with pytest.raises(fr.NodeError, match="приватност"):
            asyncio.run(fr.run_node(None, None, None, run, node, ctx))


def test_unverified_http_destination_fails_before_render_or_network(monkeypatch):
    from services import flow_engine as fe

    def forbidden(*args, **kwargs):
        raise AssertionError("render/network must not occur")

    monkeypatch.setattr(fe, "render", forbidden)
    for method in ("GET", "POST"):
        with pytest.raises(fr.NodeError, match="приватност"):
            asyncio.run(fr._http(None, {"method": method, "url": "{{event.url}}",
                                     "body": "{{event.message}}"},
                                 fr.initial_ctx("message.received", {"message": "PRIVATE"})))


def test_failure_alert_omits_raw_flow_name_and_error(monkeypatch):
    from database import db

    class Pool:
        async def fetchval(self, sql, *args):
            assert "owner_id" in sql
            assert 5 in args
            return None

    sent = []

    async def notify(pool, bot, owner, pref, card, **kwargs):
        sent.append((owner, card))
        return True

    monkeypatch.setattr(db, "notify_if_enabled", notify)
    asyncio.run(fr._alert_failure(Pool(), None, {"id": 1, "flow_id": 9, "owner_id": 5,
                                              "flow_name": "PRIVATE_FLOW"},
                                 "PRIVATE_ERROR"))
    assert len(sent) == 1
    assert sent[0][0] == 5 and "PRIVATE_" not in sent[0][1]
    assert "истории" in sent[0][1]


def test_legacy_run_is_failed_without_following_error_edge(monkeypatch):
    from services import flow_engine as fe

    class Pool:
        writes = []
        async def execute(self, sql, *args):
            self.writes.append((sql, args))
        async def fetchval(self, *args):
            return "PRIVATE_FLOW"

    async def forbidden(*args):
        raise AssertionError("legacy node must never run")

    monkeypatch.setattr(fr, "run_node", forbidden)
    graph = fe.validate_graph({"nodes": [
        {"id": "n1", "type": "trigger.operation", "params": {}},
        {"id": "n2", "type": "logic.set", "params": {"name": "x", "value": "{{event.error}}"}},
        {"id": "n3", "type": "logic.set", "params": {"name": "y", "value": "ok"}},
    ], "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "out": "error", "to": "n3"}]})
    ctx = fr.initial_ctx("operation.finished", {"error": "PRIVATE_ERROR"})
    queued = [{"node": "n2", "at": None}]
    run = {"id": 1, "flow_id": 9, "owner_id": 5, "is_test": True,
           "trigger_kind": "test", "graph_snapshot": graph, "queue": queued,
           "ctx": ctx, "steps": 1, "node_log": []}
    pool = Pool()
    asyncio.run(fr.advance(pool, None, None, run))
    assert run["status"] == "failed" and "приватност" in run["error"]
    assert run["queue"] == [{"node": "n2", "at": None}]
    assert run["ctx"] == ctx and len(pool.writes) == 1
    assert "PRIVATE_" not in run["error"]


@pytest.mark.asyncio
async def test_signed_operation_run_keeps_typed_context_and_does_not_select_raw(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import flow_engine as fe, mini_app_api, mini_app_flows
    from services.mini_app_auth import make_token
    token = "1:synthetic-flow-privacy"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: token)
    graph = fe.validate_graph({"nodes": [
        {"id": "n1", "type": "trigger.operation", "params": {}},
        {"id": "n2", "type": "logic.set", "params": {"name": "x", "value": "{{event.error}}"}},
    ], "edges": [{"from": "n1", "to": "n2"}]})
    class Pool:
        async def fetchrow(self, sql, *args):
            if "flow_definitions" in sql:
                return {"id": 9, "owner_id": 5, "graph": graph} if args == (9, 5) else None
            assert "operation_queue" in sql and args[0] == 5
            assert "label" not in sql and "error_msg" not in sql and "result" not in sql
            return {"id": 7, "op_type": "mass_invite", "status": "failed",
                    "done_items": 2, "total_items": 5}

    captured = []
    async def start(pool, flow, node, ctx, **kw):
        captured.append(ctx)
        assert kw == {"kind": "test", "is_test": True}
        return 88

    monkeypatch.setattr(fr, "start_run", start)
    app = web.Application()
    mini_app_flows.setup_routes(app, Pool())
    path = "/api/miniapp/flows/9/run"
    def auth(uid):
        return {"Authorization": "Bearer " + make_token(uid, token)}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post(path, json={})).status == 401
        assert (await client.post(path, headers=auth(6), json={})).status == 404
        res = await client.post(path, headers=auth(5), json={})
        assert res.status == 200
        assert (await res.json())["run_id"] == 88
    assert len(captured) == 1 and captured[0]["operation_privacy_version"] == 1
    assert captured[0]["event"]["done"] == 2
    actual = await fr.run_node(None, None, None, {"owner_id": 5, "trigger_kind": "test"},
                               graph["nodes"][1], captured[0])
    assert actual[0] == "main"
