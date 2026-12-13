"""«Применить подсказку»: кривой id в теле — 400, а не 500.

Ручка делала `(body.get("id") or "").strip()`: число в id роняло её
AttributeError, список вместо объекта — тоже. Найдено прогоном всех
изменяющих ручек Mini App на живой базе.
"""
import asyncio
import json

import pytest
from aiohttp import web

from services import mini_app_api

ROUTE = "POST /api/miniapp/next_actions/apply"


class _Req:
    def __init__(self, body):
        self._body = body
        self.query = {}
        self.match_info = {}
        self.headers = {"Authorization": "Bearer t"}
        self.method = "POST"
        self.path = "/api/miniapp/next_actions/apply"
        self.app = web.Application()

    async def json(self):
        return self._body


def _handler():
    app = web.Application()
    mini_app_api.setup_routes(app, object())
    return {f"{r.method} {r.resource.canonical}": r.handler
            for r in app.router.routes()}[ROUTE]


def _call(body, monkeypatch, seen):
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 7)
    monkeypatch.setattr(mini_app_api, "parse_token", lambda *a, **k: 7)

    async def _apply(pool, uid, action_id):
        seen.append(action_id)
        return {"error": "Подсказка устарела"}

    monkeypatch.setattr(mini_app_api, "_apply_next_action", _apply)
    loop = asyncio.new_event_loop()
    try:
        resp = loop.run_until_complete(_handler()(_Req(body)))
    finally:
        loop.close()
    return resp.status, json.loads(resp.body.decode("utf-8"))


@pytest.mark.parametrize("bad", [5, ["warmup"], {"k": 1}, True])
def test_a_non_string_id_is_the_clients_fault(monkeypatch, bad):
    seen = []
    status, data = _call({"id": bad}, monkeypatch, seen)
    assert status == 400, data
    assert seen == []  # до применения дело не дошло


def test_a_list_body_does_not_crash(monkeypatch):
    seen = []
    status, _ = _call(["warmup"], monkeypatch, seen)
    assert status == 400
    assert seen == [""]


def test_a_string_id_still_reaches_the_apply(monkeypatch):
    seen = []
    status, data = _call({"id": "  warmup_more  "}, monkeypatch, seen)
    assert seen == ["warmup_more"]
    assert status == 400 and data.get("error") == "Подсказка устарела"
