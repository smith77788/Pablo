"""Веса маршрутов роя — в мини-аппе (S3, network).

Выбор цели роя (db.get_weighted_routing_target) читает bot_routing_weights, а
мини-апп этих весов не показывал и не менял: экран роя видел только
managed_bots.swarm_weight, которое маршрут не читает. Теперь есть список весов,
смена веса своего бота (0–10, как в боте) и сброс — через те же функции db.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import web
from database import db
from services import mini_app_api as M
from services import mini_app_network_routing as NR

APP = Path(__file__).resolve().parents[1] / "mini_app"
UID = 770071
ROWS = [
    {"bot_id": 1, "username": "a_bot", "first_name": "A", "cluster": "default",
     "bot_role": "conversion", "weight": 3.0, "score": 0.5},
    {"bot_id": 2, "username": None, "first_name": "B", "cluster": "default",
     "bot_role": "general", "weight": 1.0, "score": 0},
    {"bot_id": 3, "username": "c_bot", "first_name": "C", "cluster": "vip",
     "bot_role": "retention", "weight": 0.0, "score": 0},
]


class _Req:
    def __init__(self, body=None, bot_id="1"):
        self.match_info = {"bot_id": bot_id}
        self._body = body
        self.headers = {}
        self.query = {}

    async def json(self):
        return self._body


class _Pool:
    def __init__(self, owned=True):
        self.owned = owned
        self.asked = []

    async def fetchval(self, sql, *args):
        self.asked.append(args)
        return 1 if self.owned else None


def _call(monkeypatch, method, path, body=None, *, bot_id="1", plan=True, owned=True):
    writes = []

    async def _plan(pool, uid, plan_name):
        assert plan_name == "enterprise"
        return plan

    async def _weights(pool, uid):
        assert uid == UID
        return ROWS

    async def _set(pool, bid, w):
        writes.append(("set", bid, w))

    async def _reset(pool, uid):
        writes.append(("reset", uid))

    import bot.utils.subscription as sub
    monkeypatch.setattr(sub, "require_plan", _plan)
    monkeypatch.setattr(db, "get_routing_weights_for_user", _weights)
    monkeypatch.setattr(db, "set_routing_weight", _set)
    monkeypatch.setattr(db, "reset_routing_weights", _reset)
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    pool = _Pool(owned)
    app = web.Application()
    NR.setup_routes(app, pool)
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == method and (info.get("formatter") or info.get("path")) == path:
            resp = asyncio.run(r.handler(_Req(body, bot_id)))
            return resp.status, json.loads(resp.body.decode("utf-8")), writes, pool
    raise AssertionError(path)


def test_the_list_shows_each_bots_share_within_its_cluster(monkeypatch):
    st, d, _, _ = _call(monkeypatch, "GET", "/api/miniapp/network/routing")
    assert st == 200 and d["locked"] is False
    by = {it["bot_id"]: it for it in d["items"]}
    assert by[1]["share"] == 75 and by[2]["share"] == 25
    assert by[3]["share"] == 0 and by[3]["cluster"] == "vip"
    assert by[2]["username"] == "" and by[2]["name"] == "B"


def test_without_enterprise_the_list_is_locked_and_nothing_is_written(monkeypatch):
    st, d, _, _ = _call(monkeypatch, "GET", "/api/miniapp/network/routing", plan=False)
    assert st == 200 and d["locked"] and d["items"] == []
    st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/network/routing/{bot_id}",
                             {"weight": 2}, plan=False)
    assert st == 403 and not writes


def test_a_weight_is_written_for_the_owners_bot(monkeypatch):
    st, d, writes, pool = _call(monkeypatch, "POST", "/api/miniapp/network/routing/{bot_id}",
                                {"weight": "1,5"}, bot_id="2")
    assert st == 200 and d["weight"] == 1.5
    assert writes == [("set", 2, 1.5)]
    assert pool.asked == [(2, UID)]


def test_a_foreign_bot_gets_no_weight(monkeypatch):
    st, _, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/network/routing/{bot_id}",
                             {"weight": 2}, owned=False)
    assert st == 404 and not writes


def test_out_of_range_weights_are_refused_before_any_write(monkeypatch):
    for bad in (-1, 10.5, "abc", None, True, float("nan")):
        st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/network/routing/{bot_id}",
                                 {"weight": bad})
        assert st == 400 and "от 0 до 10" in d["error"] and not writes


def test_reset_drops_the_owners_weights(monkeypatch):
    st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/network/routing/reset", {})
    assert st == 200 and d["ok"] and writes == [("reset", UID)]


def test_reset_is_registered_before_the_bot_route():
    app = web.Application()
    NR.setup_routes(app, object())
    paths = [r.resource.get_info().get("path") or r.resource.get_info().get("formatter")
             for r in app.router.routes() if r.method == "POST"]
    assert paths.index("/api/miniapp/network/routing/reset") < paths.index(
        "/api/miniapp/network/routing/{bot_id}")


def test_the_swarm_screen_opens_the_weights():
    src = (APP / "screens" / "app_complaints_audience.js").read_text(encoding="utf-8")
    assert "swarmWeights()" in src and "/miniapp/network_routing.js" in src
    mod = (APP / "network_routing.js").read_text(encoding="utf-8")
    assert "export async function openRoutingWeights" in mod
    assert "/api/miniapp/network/routing/reset" in mod
