"""Повтор целей «без итога» (R3): до них операция не дошла.

Операцию остановили, отменили или оборвал перезапуск — часть целей из списка
не получила в журнале ни одной строки с итогом. «Повтор упавших» их не видит:
упавшими они не были. Код `untouched` в наборе повтора добавляет их.

Что держит набор:
  * в повтор идут цели из params без строки итога; строка «started» итогом
    не считается;
  * `untouched` складывается с обычными кодами, без дублей;
  * тип, у которого журнал пишет цель в другом виде, чем params, отказывает,
    а не повторяет уже сделанное;
  * код есть только у повтора: фильтр журнала его не принимает;
  * сводка журнала мини-аппа показывает число таких целей.
"""
from __future__ import annotations

import json

import pytest
from services import operation_bus as ob
from services import outcome_codes as oc


class _Pool:
    def __init__(self, rows, op_row):
        self.rows = rows
        self.op_row = op_row

    async def fetchval(self, query, *args):
        if "SELECT params FROM operation_queue" in query:
            return json.dumps(self.op_row["params"])
        return None

    async def fetch(self, query, *args):
        if "SELECT DISTINCT target" in query:
            # IS NOT NULL по коду итога: строка без итога целью не считается.
            return [r for r in self.rows if r.get("outcome")]
        return self.rows if "operation_log" in query else []

    async def fetchrow(self, query, *args):
        if "retry_of_op" in query or "retry_outcomes" in query:
            return None
        return self.op_row


def _src(op_type="bulk_join", params=None):
    # Отменённая операция с подтверждённой остановкой — обычный источник остатка.
    return {"owner_id": 7, "op_type": op_type, "status": "cancelled",
            "stop_confirmed": True, "receipt_pending": False, "review_required": False,
            "params": params or {"links": ["t.me/a", "t.me/b", "t.me/c", "t.me/d"],
                                 "delay": 5}}


_ROWS = [
    {"target": "t.me/a", "status": "ok", "outcome": "ok"},
    {"target": "t.me/b", "status": "error", "outcome": "flood_wait"},
    {"target": "t.me/c", "status": "started", "outcome": None},
]


@pytest.fixture
def captured(monkeypatch):
    seen: dict = {}

    async def fake_submit(pool, owner_id, op_type, params, **kw):
        seen.update(params=params, kw=kw)
        return 901

    monkeypatch.setattr(ob, "submit", fake_submit)
    return seen


@pytest.mark.asyncio
async def test_targets_the_operation_never_reached_go_to_the_retry(captured):
    res = await ob.submit_retry_failed(_Pool(_ROWS, _src()), 7, 10, ("untouched",))
    assert res["ok"] and res["count"] == 2, res
    assert captured["params"]["links"] == ["t.me/c", "t.me/d"]
    assert captured["params"]["retry_outcomes"] == ["untouched"]
    assert captured["params"]["delay"] == 5


@pytest.mark.asyncio
async def test_untouched_adds_to_other_codes_without_duplicates(captured):
    res = await ob.submit_retry_failed(_Pool(_ROWS, _src()), 7, 10,
                                       ("flood_wait", "untouched"))
    assert res["ok"] and res["count"] == 3, res
    assert captured["params"]["links"] == ["t.me/b", "t.me/c", "t.me/d"]


@pytest.mark.asyncio
async def test_alternative_param_name_is_read_like_the_executor_does(captured):
    src = _src(params={"targets": ["t.me/a", "t.me/z"]})
    res = await ob.submit_retry_failed(_Pool(_ROWS, src), 7, 10, ("untouched",))
    assert res["ok"] and captured["params"]["links"] == ["t.me/z"], res
    assert "targets" not in captured["params"]


@pytest.mark.asyncio
async def test_content_clone_compares_target_refs(captured):
    src = _src("content_clone", {"source": "@donor", "target_refs": ["@one", "@two", "@three"]})
    rows = [{"target": "@one", "status": "ok", "outcome": "ok"},
            {"target": "@two", "status": "error", "outcome": "error"}]
    res = await ob.submit_retry_failed(_Pool(rows, src), 7, 10, ("untouched",))
    assert res["ok"] and captured["params"]["target_refs"] == ["@three"], res
    assert captured["params"]["source"] == "@donor"


@pytest.mark.asyncio
async def test_type_with_another_log_format_refuses(captured):
    # mass_publish пишет в журнал не то, что стоит в channel_ids: сравнение
    # назвало бы опубликованные каналы нетронутыми и дало бы дубль постов.
    src = _src("mass_publish", {"channel_ids": [1, 2, 3]})
    res = await ob.submit_retry_failed(_Pool([], src), 7, 10, ("untouched",))
    assert not res["ok"] and "без итога" in res["reason"], res
    assert "params" not in captured


@pytest.mark.asyncio
async def test_nothing_untouched_is_an_honest_refusal(captured):
    rows = [{"target": t, "status": "ok", "outcome": "ok"}
            for t in ("t.me/a", "t.me/b", "t.me/c", "t.me/d")]
    res = await ob.submit_retry_failed(_Pool(rows, _src()), 7, 10, ("untouched",))
    assert not res["ok"] and res["reason"] == "Целей с выбранными итогами не осталось"
    assert "params" not in captured


def test_code_exists_only_for_the_retry():
    assert oc.parse_codes("untouched") is None, "фильтр журнала не должен его принимать"
    assert oc.parse_retry_codes("untouched,flood_wait") == ("untouched", "flood_wait")
    assert oc.parse_retry_codes("bogus") is None
    assert oc.label("untouched") == "Без итога: до цели не дошли"
    assert oc.UNTOUCHED not in oc.CODES


@pytest.mark.asyncio
async def test_journal_summary_counts_untouched_targets():
    from services.mini_app_operations import _untouched_count

    assert await _untouched_count(_Pool(_ROWS, _src()), 10, "bulk_join") == 2
    assert await _untouched_count(_Pool(_ROWS, _src()), 10, "mass_publish") == 0

    class _Broken(_Pool):
        async def fetch(self, query, *args):
            raise RuntimeError("db down")

    assert await _untouched_count(_Broken(_ROWS, _src()), 10, "bulk_join") == 0


def test_only_types_whose_log_matches_params_are_marked():
    marked = sorted(t for t, m in ob.OP_REGISTRY.items()
                    if (m.get("retry_targets") or {}).get("untouched"))
    assert marked == ["bulk_join", "content_clone"], marked
