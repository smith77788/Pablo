"""История целей навигатора — в мини-аппе (S3, intent_engine).

«📜 История целей», карточка цели и смена стратегии были только в боте.
Теперь мини-апп показывает цели владельца со статусом и прогнозом, карточку
с прогнозом по всем четырём стратегиям сразу и меняет стратегию у цели,
которая ещё не запущена, — прогноз пересчитывает тот же forecast_execution.
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from aiohttp import web
from database import db
from services import mini_app_api as M
from services import mini_app_intents as MI
from services.intent_planner import forecast_execution

APP = Path(__file__).resolve().parents[1] / "mini_app"
UID = 770101
NOW = datetime(2026, 12, 28, tzinfo=UTC)
PLAN = {"goal": "Каналы по столицам", "steps": ["1. Подобрать гео", "2. Создать каналы"],
        "risks": ["Мало аккаунтов"], "n_targets": 20, "n_accounts_selected": 3}


def _intent(status="draft", strategy="balanced", plan=PLAN):
    return {"id": 9, "intent_type": "presence", "description": "хочу каналы по столицам",
            "status": status, "strategy": strategy, "plan": json.dumps(plan),
            "forecast": json.dumps(forecast_execution(plan, strategy=strategy)),
            "created_at": NOW}


class _Req:
    def __init__(self, body=None, intent_id="9", query=None):
        self.match_info = {"intent_id": intent_id}
        self._body = body
        self.query = query or {}
        self.headers = {}

    async def json(self):
        return self._body


class _Pool:
    def __init__(self, rows, total):
        self.rows, self.total, self.asked = rows, total, []

    async def fetch(self, sql, *args):
        self.asked.append(("fetch", sql, args))
        assert "owner_id=$1" in sql and args[0] == UID
        return self.rows

    async def fetchval(self, sql, *args):
        self.asked.append(("count", sql, args))
        assert "owner_id=$1" in sql and args[0] == UID
        return self.total


def _call(monkeypatch, method, path, body=None, *, row=None, plan=True,
          rows=(), total=0, intent_id="9", query=None):
    import bot.utils.subscription as sub
    writes = []
    state = {"row": row}

    async def _plan(pool, uid, plan_name):
        assert uid == UID and plan_name == MI.MIN_PLAN
        return plan

    async def _get(pool, iid, uid):
        assert uid == UID
        return state["row"] if state["row"] and iid == state["row"]["id"] else None

    async def _upd(pool, iid, uid, strategy, forecast):
        writes.append((iid, uid, strategy, forecast))
        state["row"] = {**state["row"], "strategy": strategy, "forecast": json.dumps(forecast)}

    monkeypatch.setattr(sub, "require_plan", _plan)
    monkeypatch.setattr(db, "get_intent", _get)
    monkeypatch.setattr(db, "update_intent_strategy", _upd)
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    pool = _Pool(list(rows), total)
    app = web.Application()
    MI.setup_routes(app, pool)
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == method and (info.get("formatter") or info.get("path")) == path:
            resp = asyncio.run(r.handler(_Req(body, intent_id, query)))
            return resp.status, json.loads(resp.body.decode("utf-8")), writes, pool
    raise AssertionError(path)


def test_the_list_shows_status_strategy_and_a_true_total(monkeypatch):
    st, d, _, pool = _call(monkeypatch, "GET", "/api/miniapp/intents",
                           rows=[_intent()], total=7, query={"limit": "1"})
    assert st == 200 and d["total"] == 7 and d["has_more"] and d["shown"] == 1
    it = d["items"][0]
    assert it["status_label"] == "черновик" and it["type_label"] == "Присутствие в гео"
    assert it["editable"] and it["strategy_label"] == "⚖️ Сбалансированная"
    assert it["forecast"]["minutes"] > 0 and 0 < it["forecast"]["success"] <= 100
    assert pool.asked[0][2][1:] == (1, 0)


def test_without_starter_the_list_is_locked_and_nothing_is_read(monkeypatch):
    st, d, _, pool = _call(monkeypatch, "GET", "/api/miniapp/intents", plan=False)
    assert st == 200 and d["locked"] and d["items"] == [] and not pool.asked


def test_the_card_compares_all_four_strategies(monkeypatch):
    st, d, _, _ = _call(monkeypatch, "GET", "/api/miniapp/intents/{intent_id}", row=_intent())
    assert st == 200 and d["steps"] == PLAN["steps"] and d["risks"] == PLAN["risks"]
    assert [s["strategy"] for s in d["strategies"]] == list(MI.STRATEGIES)
    by = {s["strategy"]: s for s in d["strategies"]}
    want = forecast_execution(PLAN, strategy="fastest")
    assert by["fastest"]["minutes"] == want["duration_minutes"]
    assert by["safest"]["risk"] < by["fastest"]["risk"]


def test_a_foreign_or_unknown_intent_is_not_found(monkeypatch):
    st, _, _, _ = _call(monkeypatch, "GET", "/api/miniapp/intents/{intent_id}",
                        row=_intent(), intent_id="10")
    assert st == 404
    st, _, _, _ = _call(monkeypatch, "GET", "/api/miniapp/intents/{intent_id}", intent_id="x")
    assert st == 400


def test_a_draft_takes_a_new_strategy_and_a_new_forecast(monkeypatch):
    st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/intents/{intent_id}/strategy",
                             {"strategy": "safest"}, row=_intent())
    assert st == 200 and d["strategy"] == "safest"
    assert writes == [(9, UID, "safest", forecast_execution(PLAN, strategy="safest"))]


def test_a_started_intent_keeps_its_strategy(monkeypatch):
    for status in ("executing", "completed", "failed", "cancelled"):
        st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/intents/{intent_id}/strategy",
                                 {"strategy": "fastest"}, row=_intent(status=status))
        assert st == 409 and "до запуска" in d["error"] and not writes


def test_an_unknown_strategy_is_refused_before_any_read(monkeypatch):
    for bad in ("turbo", None, 1, ""):
        st, _, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/intents/{intent_id}/strategy",
                                 {"strategy": bad}, row=_intent())
        assert st == 400 and not writes


def test_broken_json_in_the_row_does_not_fail():
    assert MI.as_dict("не json") == {} and MI.as_dict("[1]") == {} and MI.as_dict(None) == {}
    assert MI.forecast_view({}) is None


def test_the_plan_screen_opens_the_history():
    src = (APP / "screens" / "growth_plan.js").read_text(encoding="utf-8")
    assert "openIntentHistory()" in src and "/miniapp/intent_history.js" in src
    mod = (APP / "intent_history.js").read_text(encoding="utf-8")
    assert "export async function openIntentHistory" in mod
    assert "/api/miniapp/intents?limit=" in mod and "offset=" in mod and "/strategy" in mod
