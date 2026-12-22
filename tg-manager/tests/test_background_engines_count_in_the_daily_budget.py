"""Фоновые движки учитывают свои действия в суточном бюджете аккаунта.

Аудит 22.12.2026 (AUDIT_MODULES.md, §3, «Уточнение S1»): прогрев в чатах,
оживление аккаунтов и сетка контента действовали в Telegram мимо исполнителя
и не писали operation_audit. Суточный бюджет (account_budget.filter_within_budget)
считается ровно по этим строкам, поэтому после дня прогрева аккаунт брался в
операции так, будто сегодня ничего не делал. Теперь каждое видимое другим
людям действие (реакция, сообщение, публикация) проходит через
account_budget.record_actions.
"""
from __future__ import annotations

import asyncio
import os

from services import account_budget, activity_engine, chat_warmup

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Pool:
    async def fetchrow(self, *a):
        return None

    async def execute(self, *a):
        return "OK"


def _recorded(monkeypatch):
    calls = []

    async def record(pool, owner_id, account_id, action, n=1, **kw):
        calls.append((owner_id, account_id, action, n))

    monkeypatch.setattr(account_budget, "record_actions", record)
    return calls


def test_a_warmup_message_counts_every_sent_part(monkeypatch):
    calls = _recorded(monkeypatch)
    session = {"id": 7, "owner_id": 4401}
    asyncio.run(chat_warmup._log(_Pool(), session, "ok", kind="reply", text="привет",
                                 account_id=55, actions=2))
    assert calls == [(4401, 55, "post", 2)]


def test_a_warmup_reaction_counts_as_a_reaction(monkeypatch):
    calls = _recorded(monkeypatch)
    asyncio.run(chat_warmup._log(_Pool(), {"id": 7, "owner_id": 4401}, "ok",
                                 kind="reaction", account_id=55))
    assert calls == [(4401, 55, "reaction", 1)]


def test_a_skipped_warmup_turn_counts_nothing(monkeypatch):
    calls = _recorded(monkeypatch)
    asyncio.run(chat_warmup._log(_Pool(), {"id": 7, "owner_id": 4401}, "skip",
                                 "аккаунт занят", account_id=55))
    assert calls == []


def test_activity_counts_only_actions_visible_to_people():
    assert activity_engine._BUDGET_ACTION == {"send_reaction": "reaction",
                                              "send_comment": "post"}
    for action in activity_engine._BUDGET_ACTION.values():
        assert action in account_budget._COUNTED_ACTIONS, (
            f"{action!r} не считается бюджетом: record_actions молча его выбросит")


def test_engines_call_the_budget_after_a_successful_action():
    for rel in ("services/activity_engine.py", "services/content_mesh.py"):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
            src = fh.read()
        assert "account_budget.record_actions(" in src, f"{rel} не пишет в суточный бюджет"
