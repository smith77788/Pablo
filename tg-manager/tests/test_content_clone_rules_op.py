"""Правила клонирования доходят от мини-аппа до движка (R9, шаг 2).

Исполнитель операции content_clone передаёт правила в clone_to_channel,
переводит пост один раз на все цели, считает пропущенные правилом посты и
отказывает на битых правилах и на пересылке с правилами. Мини-апп принимает
правила, проверяет их и ставит режим копирования.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from services import clone_rules
from tests.miniapp_source import api_source


class _Pool:
    async def fetch(self, query, *args):
        return []

    async def fetchrow(self, query, *args):
        if "SELECT status FROM operation_queue" in query:
            return {"status": "running"}
        return None

    async def fetchval(self, query, *args):
        return 0

    async def execute(self, query, *args):
        return "UPDATE 1"


ACC = {"id": 980021, "phone": "+70000980021", "session_str": "s1"}


@pytest.fixture
def worker(monkeypatch):
    """Исполнитель без Telegram и без базы; вызовы движка записываются."""
    from services import content_cloner_engine, op_worker, resource_selector

    calls: list[dict] = []
    results: list[dict] = []

    async def _clone(session, acc, source_ref, target_ref, msg_ids, mode, *, rules=None,
                     translate=None):
        calls.append({"target": target_ref, "mode": mode, "rules": rules,
                      "translate": translate})
        return results.pop(0) if results else {
            "ok": len(msg_ids), "fail": 0, "skipped": 0, "errors": [],
            "flood_wait": 0, "peer_flood": False}

    async def _select(pool, owner_id, **kw):
        return [dict(ACC)]

    async def _same(op_id, accounts, owner_id=None):
        return accounts

    async def _not_quarantined(pool, op_id, accounts):
        return accounts, []

    async def _no(*a, **kw):
        return set()

    async def _false(*a, **kw):
        return False

    async def _zero(pool, owner_id, base):
        return 0.0

    async def _nothing(*a, **kw):
        return None

    monkeypatch.setattr(content_cloner_engine, "clone_to_channel", _clone)
    monkeypatch.setattr(resource_selector, "select_all_active", _select)
    monkeypatch.setattr(op_worker, "_claim_available_accounts", _same)
    monkeypatch.setattr(op_worker, "_filter_quarantined_accounts", _not_quarantined)
    monkeypatch.setattr(op_worker, "completed_targets", _no)
    monkeypatch.setattr(op_worker, "_is_cancelled", _false)
    monkeypatch.setattr(op_worker, "_governed_delay", _zero)
    monkeypatch.setattr(op_worker, "_journal_write", _nothing)

    async def run(params):
        base = {"source_ref": "@src", "target_refs": ["@a", "@b"], "msg_ids": [1, 2],
                "account_ids": [ACC["id"]], "mode": "copy"}
        return await op_worker._exec_content_clone(_Pool(), object(), 91, 555,
                                                   {**base, **params})

    return run, calls, results


def test_rules_reach_the_engine_with_one_translator_for_all_targets(worker):
    run, calls, _ = worker
    res = asyncio.run(run({"rules": {"replace": [["a", "b"]], "translate_to": "en",
                                     "topic_id": "5"}}))
    assert res["status"] == "done" and res["ok"] == 2
    assert [c["rules"] for c in calls] == [
        {"replace": [["a", "b"]], "translate_to": "en", "topic_id": 5}] * 2
    assert calls[0]["translate"] is not None
    assert calls[0]["translate"] is calls[1]["translate"], \
        "у каждой цели свой переводчик — один пост переводится по разу на канал"


def test_without_rules_nothing_changes(worker):
    run, calls, _ = worker
    res = asyncio.run(run({"mode": "forward"}))
    assert res["status"] == "done"
    assert calls[0]["rules"] == {} and calls[0]["translate"] is None


def test_target_where_every_post_was_skipped_is_not_a_failure(worker):
    run, calls, results = worker
    results.extend([
        {"ok": 0, "fail": 0, "skipped": 2, "errors": [], "flood_wait": 0, "peer_flood": False},
        {"ok": 1, "fail": 0, "skipped": 1, "errors": [], "flood_wait": 0, "peer_flood": False},
    ])
    res = asyncio.run(run({"rules": {"skip_links": True}}))
    assert res["ok"] == 2 and res["failed"] == 0
    assert "пропущено по правилу (есть ссылка): 3" in res["summary"]


@pytest.mark.parametrize("params, words", [
    ({"rules": {"link": "nope"}}, "https://"),
    ({"mode": "forward", "rules": {"skip_links": True}}, "только при копировании"),
])
def test_bad_rules_fail_the_operation_before_any_post(worker, params, words):
    run, calls, _ = worker
    res = asyncio.run(run(params))
    assert res["status"] == "failed" and words in res["summary"]
    assert calls == []


def test_translator_asks_once_per_post_and_language():
    asked = []

    async def complete(prompt, **kw):
        asked.append((prompt, kw["system"], kw["owner_id"]))
        return " Hello " if prompt == "Привет" else ""

    tr = clone_rules.make_translator(555, complete=complete)
    assert asyncio.run(tr("Привет", "en")) == "Hello"
    assert asyncio.run(tr("Привет", "en")) == "Hello"
    assert len(asked) == 1 and "en" in asked[0][1] and asked[0][2] == 555
    assert asyncio.run(tr("Пусто", "en")) is None
    assert asyncio.run(tr("Пусто", "en")) is None
    assert len(asked) == 3, "пустой ответ запомнен — следующая цель не попробует снова"


def _handler(name: str) -> str:
    api = api_source()
    i = api.index(f"async def {name}(request")
    return api[i:api.index("\n    async def ", i + 10)]


def test_mini_app_checks_rules_and_switches_to_copy():
    h = _handler("content_cloner_submit")
    assert 'clone_rules.normalize_rules(body.get("rules"))' in h
    assert re.search(r'except clone_rules\.CloneRulesError as exc:\s*return _err\(str\(exc\), 400\)', h)
    assert '("copy" if rules else "forward")' in h, "без правил режим по умолчанию сменился"
    assert "работают только при копировании" in h
    assert 'params["rules"] = rules' in h
