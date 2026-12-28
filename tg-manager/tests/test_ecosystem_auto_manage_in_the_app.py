"""Авто-управление экосистемой — в мини-аппе (S3, раздел ecosystems).

В боте у экосистемы была кнопка «🤖 Автоуправление: ВКЛ/ВЫКЛ»: фоновый цикл
раз в 6 часов добавляет новые каналы владельца и убирает из экосистемы те, что
не постят больше 30 дней. В мини-аппе флаг не было видно и включить его было
нельзя. Теперь карточка экосистемы показывает состояние и переключает его.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import web

from services import mini_app_api as M
from services import mini_app_networks as N

APP = Path(__file__).resolve().parents[1] / "mini_app"
UID = 770041


class _Req:
    def __init__(self, body):
        self.match_info = {"eco_id": "12"}
        self._body = body
        self.headers = {}
        self.rel_url = type("U", (), {"query": {}})()
        self.query = {}
        self.query_string = ""

    async def json(self):
        return self._body


def _call(monkeypatch, body, found=True):
    from services import ecosystem_brain
    seen = []

    async def _set(pool, eco_id, owner_id, enabled):
        seen.append((eco_id, owner_id, enabled))
        return found
    monkeypatch.setattr(ecosystem_brain, "set_auto_manage", _set)
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    app = web.Application()
    N.setup_routes(app, object())
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == "POST" and info.get("formatter") == "/api/miniapp/ecosystem/{eco_id}/auto_manage":
            resp = asyncio.run(r.handler(_Req(body)))
            return resp.status, json.loads(resp.body.decode("utf-8")), seen
    raise AssertionError("route")


def test_the_switch_goes_through_the_owner_scoped_setter(monkeypatch):
    st, d, seen = _call(monkeypatch, {"enabled": True})
    assert st == 200 and d["auto_manage"] is True and seen == [(12, UID, True)]


def test_a_foreign_ecosystem_is_not_found(monkeypatch):
    st, _, _ = _call(monkeypatch, {"enabled": False}, found=False)
    assert st == 404


def test_only_a_real_yes_or_no_is_accepted(monkeypatch):
    st, _, seen = _call(monkeypatch, {"enabled": "да"})
    assert st == 400 and not seen


def test_the_card_shows_and_flips_the_flag():
    js = (APP / "screens" / "app_presence.js").read_text(encoding="utf-8")
    assert "d.auto_manage" in js and "ecoAutoManage(" in js
    assert "/auto_manage'" in js
