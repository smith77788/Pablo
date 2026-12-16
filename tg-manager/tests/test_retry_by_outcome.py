"""Повтор по кодам итога и повторное нажатие (R3, шаг 2).

Что держит набор:
  * повтор с `outcomes` берёт только цели с этими кодами итога, а успешные
    цели не берёт никогда;
  * «ok» в наборе — отказ, а не повтор успешных целей;
  * повторное нажатие, пока такой же повтор ещё стоит или идёт, отвечает тем
    же op_id с "duplicate": True, а не 409;
  * иной идущий повтор семьи — по-прежнему отказ 409;
  * ручка мини-аппа: неизвестный код — 400, без тела — как раньше.
"""
from __future__ import annotations

import json

import pytest
from services import operation_bus as ob


class _Pool:
    """Пул без acquire: замок на повтор деградирует в «без замка»."""

    def __init__(self, rows, op_row, live=None):
        self.rows = rows
        self.op_row = op_row
        self.live = live          # (id, total_items, retry_outcomes) идущего повтора
        self.queries: list[str] = []

    async def fetchval(self, query, *args):
        self.queries.append(query)
        if "journal_pruned" in query:
            return 0
        if "status = ANY($3::text[])" in query and self.live:
            return self.live[0]
        return None

    async def fetch(self, query, *args):
        self.queries.append(query)
        return self.rows if "operation_log" in query else []

    async def fetchrow(self, query, *args):
        self.queries.append(query)
        if "retry_outcomes" in query:
            if self.live and json.loads(args[4]) == self.live[2]:
                return {"id": self.live[0], "total_items": self.live[1]}
            return None
        if "retry_of_op" in query:
            return None           # цепочка повторов: предков нет
        return self.op_row


def _src(op_type="bulk_join", params=None):
    return {"owner_id": 7, "op_type": op_type, "status": "partial",
            "params": params or {"links": ["t.me/a", "t.me/b", "t.me/c", "t.me/d"]}}


_ROWS = [
    {"target": "t.me/a", "status": "error", "outcome": "flood_wait"},
    {"target": "t.me/b", "status": "error", "outcome": "not_found"},
    {"target": "t.me/c", "status": "ok", "outcome": "ok"},
    {"target": "t.me/d", "status": "error", "outcome": "error"},
]


@pytest.fixture
def captured(monkeypatch):
    seen: dict = {}

    async def fake_submit(pool, owner_id, op_type, params, **kw):
        seen.update(params=params, kw=kw)
        return 900

    monkeypatch.setattr(ob, "submit", fake_submit)
    return seen


@pytest.mark.asyncio
async def test_only_selected_outcomes_are_retried(captured):
    res = await ob.submit_retry_failed(_Pool(_ROWS, _src()), 7, 10, ("flood_wait", "error"))
    assert res["ok"] and res["op_id"] == 900 and res["count"] == 2, res
    assert captured["params"]["links"] == ["t.me/a", "t.me/d"]
    assert captured["params"]["retry_outcomes"] == ["flood_wait", "error"]
    assert res["outcomes"] == ["flood_wait", "error"]


@pytest.mark.asyncio
async def test_without_outcomes_all_errors_are_retried_as_before(captured):
    res = await ob.submit_retry_failed(_Pool(_ROWS, _src()), 7, 10)
    assert res["ok"] and res["count"] == 3, res
    assert captured["params"]["links"] == ["t.me/a", "t.me/b", "t.me/d"]
    assert "retry_outcomes" not in captured["params"]


@pytest.mark.asyncio
async def test_retry_of_a_retry_does_not_inherit_the_filter(captured):
    """Ключ фильтра исходной операции не протекает в повтор без фильтра."""
    src = _src(params={"links": ["t.me/a"], "retry_outcomes": ["flood_wait"]})
    await ob.submit_retry_failed(_Pool(_ROWS[:1], src), 7, 10)
    assert "retry_outcomes" not in captured["params"]


@pytest.mark.asyncio
async def test_successful_targets_are_never_retried(captured):
    res = await ob.submit_retry_failed(_Pool(_ROWS, _src()), 7, 10, ("ok",))
    assert not res["ok"] and res["reason"] == "Успешные цели не повторяются"
    assert "params" not in captured


@pytest.mark.asyncio
async def test_no_targets_with_selected_outcomes(captured):
    res = await ob.submit_retry_failed(_Pool(_ROWS, _src()), 7, 10, ("peer_flood",))
    assert not res["ok"] and res["reason"] == "Целей с выбранными итогами не осталось"
    assert "params" not in captured


@pytest.mark.asyncio
async def test_second_press_returns_the_same_operation(captured):
    pool = _Pool(_ROWS, _src(), live=(55, 2, ["flood_wait", "error"]))
    res = await ob.submit_retry_failed(pool, 7, 10, ("flood_wait", "error"), reuse_live=True)
    assert res["ok"] and res["op_id"] == 55 and res["duplicate"] is True, res
    assert res["count"] == 2
    assert "params" not in captured, "второе нажатие поставило вторую операцию"


@pytest.mark.asyncio
async def test_without_reuse_live_a_second_press_is_refused_as_before(captured):
    """Бот и «повторить все» по-прежнему получают 409 «повтор уже идёт»."""
    pool = _Pool(_ROWS, _src(), live=(55, 2, []))
    res = await ob.submit_retry_failed(pool, 7, 10)
    assert not res["ok"] and res["code"] == 409 and res.get("live_op_id") == 55, res
    assert "params" not in captured


@pytest.mark.asyncio
async def test_a_different_live_retry_is_still_refused(captured):
    """Идёт повтор с другим набором кодов — второй пошёл бы параллельно."""
    pool = _Pool(_ROWS, _src(), live=(55, 2, ["flood_wait"]))
    res = await ob.submit_retry_failed(pool, 7, 10, ("error",), reuse_live=True)
    assert not res["ok"] and res["code"] == 409 and res.get("live_op_id") == 55, res
    assert "params" not in captured


def test_collect_reads_the_outcome_column():
    """Код итога берётся тем же выражением, что у журнала (/log)."""
    import inspect

    assert "sql_outcome(" in inspect.getsource(ob.collect_failed_targets)


# ── Ручка мини-аппа ─────────────────────────────────────────────────────────

class _Req:
    def __init__(self, body=None, raw=None):
        self._body = body
        self._raw = raw
        self.match_info = {"op_id": "10"}
        self.query: dict = {}
        self.headers: dict = {}
        self.can_read_body = body is not None or raw is not None

    async def json(self):
        if self._raw is not None:
            return json.loads(self._raw)
        return self._body


def _handler():
    from aiohttp import web
    from services import mini_app_api

    app = web.Application()
    mini_app_api.setup_routes(app, object())
    for route in app.router.routes():
        info = route.resource.get_info() if route.resource else {}
        if route.method == "POST" and info.get("formatter") == "/api/miniapp/operation/{op_id}/retry_targets":
            return route.handler
    raise AssertionError("ручка точечного повтора не найдена")


@pytest.fixture
def door(monkeypatch):
    from services import mini_app_api

    calls: list = []

    async def fake_retry(pool, uid, op_id, outcomes=None, *, reuse_live=False):
        calls.append((uid, op_id, outcomes))
        assert reuse_live is True, "кнопка мини-аппа не просит вернуть идущий повтор"
        return {"ok": True, "op_id": 77, "count": 3, "reason": "",
                "duplicate": bool(outcomes and "error" in outcomes)}

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 7)
    monkeypatch.setattr(ob, "submit_retry_failed", fake_retry)
    return calls


def _json(resp):
    return json.loads(resp.body)


@pytest.mark.asyncio
async def test_door_without_body_works_as_before(door):
    resp = await _handler()(_Req())
    assert resp.status == 200, resp.body
    assert door == [(7, 10, None)]
    body = _json(resp)
    assert body["op_id"] == 77 and body["outcomes"] == [] and "duplicate" not in body


@pytest.mark.asyncio
async def test_door_passes_outcomes_and_reports_duplicate(door):
    resp = await _handler()(_Req({"outcomes": ["flood_wait", "error"]}))
    assert resp.status == 200, resp.body
    assert door == [(7, 10, ("flood_wait", "error"))]
    body = _json(resp)
    assert body["outcomes"] == ["flood_wait", "error"] and body["duplicate"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"outcomes": ["no_such_code"]},
    {"outcomes": "flood_wait"},
])
async def test_door_refuses_unknown_codes(door, payload):
    resp = await _handler()(_Req(payload))
    assert resp.status == 400, resp.body
    assert door == [], "неизвестный код дошёл до движка"


@pytest.mark.asyncio
async def test_door_refuses_broken_json(door):
    resp = await _handler()(_Req(raw="{не json"))
    assert resp.status == 400
    assert door == []
