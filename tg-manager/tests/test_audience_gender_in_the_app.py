"""Пол аудитории — в мини-аппе (S3: audience_parser, dm_campaigns, mass_inviter).

В боте у аудитории была «🚻 Определение пола»: оценка по имени и выгрузка
только нужного пола. В мини-аппе фильтр по полу понимал сервер
(audience_filters), но экран его не слал, а размечать пол было нечем — фильтр
был мёртвым. Теперь экран аудитории размечает пол и фильтрует по нему, а
выгрузка берёт тот же фильтр.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import web

from services import mini_app_api as M
from services import mini_app_parser as P

APP = Path(__file__).resolve().parents[1] / "mini_app"
UID = 770051


class _Req:
    def __init__(self, body):
        self.match_info = {}
        self._body = body
        self.headers = {}
        self.rel_url = type("U", (), {"query": {}})()
        self.query = {}
        self.query_string = ""

    async def json(self):
        return self._body


def _call(monkeypatch, body):
    from services import gender_classifier
    seen = []

    async def _classify(pool, owner_id, run_id=None):
        seen.append((owner_id, run_id))
        return {"m": 3, "f": 2, "unknown": 1, "total": 6}
    monkeypatch.setattr(gender_classifier, "classify_audience", _classify)
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    app = web.Application()
    P.setup_routes(app, object())
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == "POST" and info.get("path") == "/api/miniapp/parser/audience/gender":
            resp = asyncio.run(r.handler(_Req(body)))
            return resp.status, json.loads(resp.body.decode("utf-8")), seen
    raise AssertionError("route")


def test_the_whole_audience_is_marked_by_the_owner(monkeypatch):
    st, d, seen = _call(monkeypatch, {})
    assert st == 200 and (d["m"], d["f"], d["unknown"], d["total"]) == (3, 2, 1, 6)
    assert seen == [(UID, None)]


def test_one_base_can_be_marked(monkeypatch):
    st, _, seen = _call(monkeypatch, {"run_id": 7})
    assert st == 200 and seen == [(UID, 7)]
    st, _, _ = _call(monkeypatch, {"run_id": "x"})
    assert st == 400


def test_the_screen_sends_the_gender_filter_to_list_and_export():
    js = (APP / "screens" / "app_complaints_audience.js").read_text(encoding="utf-8")
    qs = js[js.index("function audFilterQS()"):]
    qs = qs[:qs.index("\n}\n")]
    assert "'&gender=' + window.AUD_GENDER" in qs
    # Выгрузка и список берут один и тот же audFilterQS().
    assert "export?format='+f+audFilterQS()" in js
    assert "/api/miniapp/parser/audience/gender'" in js and "cycleAudGender()" in js
