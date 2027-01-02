"""Действия над новым пользователем — в мини-аппе (S3, lead_actions).

В боте у уведомления о новом человеке были «В CRM», «Стадия», «Заметка»,
«Напомнить», «⭐» и выбор аккаунта-менеджера; экран «Новые пользователи»
мини-аппа был только списком. Теперь те же действия идут через lead_desk —
тот же путь, что у бота, с записью в журнал лида.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web

from services import lead_desk as ld
from services import mini_app_api as M
from services import mini_app_lead_actions as LA

APP = Path(__file__).resolve().parents[1] / "mini_app"
UID = 770061
LEAD = {"id": 5, "tg_user_id": 99, "username": "u", "first_name": "Аня", "last_name": None}


class _Req:
    def __init__(self, body, lead_id="5"):
        self.match_info = {"lead_id": lead_id}
        self._body = body
        self.headers = {}
        self.rel_url = type("U", (), {"query": {}})()
        self.query = {}
        self.query_string = ""

    async def json(self):
        return self._body


def _call(monkeypatch, method, path, body=None, lead=LEAD, lead_id="5"):
    log = []

    async def _get(pool, owner_id, lead_id):
        assert owner_id == UID
        return dict(lead) if lead else None

    async def _log(pool, owner_id, lead_id, action, **kw):
        log.append((action, kw))
    monkeypatch.setattr(ld, "get_lead", _get)
    monkeypatch.setattr(ld, "log_action", _log)
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    app = web.Application()
    LA.setup_routes(app, object())
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == method and (info.get("formatter") or info.get("path")) == path:
            resp = asyncio.run(r.handler(_Req(body, lead_id)))
            return resp.status, json.loads(resp.body.decode("utf-8")), log
    raise AssertionError(path)


def test_to_crm_goes_through_the_lead_desk_and_is_logged(monkeypatch):
    async def _crm(pool, owner_id, lead):
        return {"contact_id": "c", "created": True, "stage": "lead", "stage_label": "Лид"}
    monkeypatch.setattr(ld, "to_crm", _crm)
    st, d, log = _call(monkeypatch, "POST", "/api/miniapp/lead/{lead_id}/crm", {})
    assert st == 200 and d["created"] and d["stage_label"] == "Лид"
    assert log == [("crm", {"via": "app", "detail": "Лид", "status": "in_crm"})]


def test_a_foreign_lead_is_not_found(monkeypatch):
    st, _, log = _call(monkeypatch, "POST", "/api/miniapp/lead/{lead_id}/favorite", {}, lead=None)
    assert st == 404 and not log


def test_an_unknown_stage_is_refused_before_any_write(monkeypatch):
    async def _never(*a, **k):
        raise AssertionError("стадию не пишем")
    monkeypatch.setattr(ld, "set_stage", _never)
    st, d, _ = _call(monkeypatch, "POST", "/api/miniapp/lead/{lead_id}/stage", {"stage": "drop"})
    assert st == 400 and "стадия" in d["error"]


def test_a_reminder_the_queue_did_not_take_is_said(monkeypatch):
    async def _rem(pool, owner_id, lead, key, reply_markup=None):
        return {"due": datetime.now(timezone.utc), "label": "завтра", "queued": False}
    monkeypatch.setattr(ld, "schedule_reminder", _rem)
    st, d, log = _call(monkeypatch, "POST", "/api/miniapp/lead/{lead_id}/remind", {"key": "1d"})
    assert st == 409 and "не приняла" in d["error"]
    assert log[0][0] == "remind" and log[0][1]["ok"] is False
    st, _, _ = _call(monkeypatch, "POST", "/api/miniapp/lead/{lead_id}/remind", {"key": "99y"})
    assert st == 400


def test_an_empty_note_is_refused(monkeypatch):
    st, _, _ = _call(monkeypatch, "POST", "/api/miniapp/lead/{lead_id}/note", {"text": "   "})
    assert st == 400


def test_only_a_live_own_account_becomes_the_manager(monkeypatch):
    async def _set(pool, owner_id, account_id):
        return account_id == 7
    monkeypatch.setattr(ld, "set_manager", _set)
    st, _, _ = _call(monkeypatch, "POST", "/api/miniapp/leads/manager", {"account_id": 7})
    assert st == 200
    st, d, _ = _call(monkeypatch, "POST", "/api/miniapp/leads/manager", {"account_id": 8})
    assert st == 409 and "другой" in d["error"]


def test_the_lead_list_opens_the_card_and_the_manager_picker():
    js = (APP / "screens" / "lead_desk.js").read_text(encoding="utf-8")
    assert "_ldLead(${Number(l.id)})" in js and "_ldx('openLeadManager')" in js
    mod = (APP / "lead_actions.js").read_text(encoding="utf-8")
    for fn in ("openLeadCard", "openLeadManager"):
        assert f"function {fn}(" in mod
    for path in ("'crm'", "'stage'", "'note'", "'remind'", "'favorite'", "/leads/manager'"):
        assert path in mod
