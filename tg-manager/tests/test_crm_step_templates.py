"""Шаблоны шагов CRM: взятый владельцем текст заменяет новый вызов ИИ."""
from __future__ import annotations

import asyncio
import pathlib
from datetime import datetime, timezone

from services import crm_next_step
from services import crm_step_templates as T

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def test_situation_skips_waiting_and_word_specific_steps():
    ctx = {"crm": {"stage": "proposal"}}
    assert T.situation(ctx, {"action": "Напомнить о себе"}) == "proposal|Напомнить о себе"
    assert T.situation({**ctx, "waiting": True}, {"action": "Напомнить о себе"}) is None
    assert T.situation(ctx, {"action": "Ответить на последнее сообщение"}) is None
    assert T.valid("proposal|Напомнить о себе") and not T.valid("x|a|b") and not T.valid("")


def test_name_round_trip():
    tpl = T.to_template("Анна, добрый день! Анна, напоминаю про предложение.", "Анна Петрова")
    assert tpl == "{name}, добрый день! {name}, напоминаю про предложение."
    assert T.fill(tpl, "Ира") == "Ира, добрый день! Ира, напоминаю про предложение."
    assert T.fill("{name}, добрый день!", "") == "Добрый день!"
    # Часть другого слова не трогаем.
    assert T.to_template("Аннабель придёт", "Анна") == "Аннабель придёт"


class _Pool:
    def __init__(self, row=None):
        self.row, self.calls = row, []

    async def fetchrow(self, q, *a):
        return self.row

    async def execute(self, q, *a):
        self.calls.append(a)


def test_suggest_uses_template_without_ai(monkeypatch):
    ctx = {"name": "Ира", "crm": {"stage": "proposal", "last_interaction_at": "2026-12-01T00:00:00+00:00"},
           "promises": [], "waiting": False}

    async def gather(pool, owner_id, contact_id):
        return dict(ctx)

    async def no_ai(*a, **k):
        raise AssertionError("ИИ не должен вызываться")

    from services import ai_gateway
    monkeypatch.setattr(crm_next_step, "gather", gather)
    monkeypatch.setattr(ai_gateway, "complete", no_ai)
    pool = _Pool({"action": "Напомнить о себе", "message": "{name}, есть минута?", "uses": 3})
    out = asyncio.run(crm_next_step.suggest(pool, 7, "c1", now=NOW))
    assert out["by"] == "template" and out["message"] == "Ира, есть минута?"
    assert out["situation"] == "proposal|Напомнить о себе"


def test_learn_and_route():
    pool = _Pool()
    assert asyncio.run(T.learn(pool, 7, "proposal|Напомнить о себе", "Напомнить о себе", "Ира, есть минута?", "Ира"))
    assert pool.calls[0][3] == "{name}, есть минута?"
    assert not asyncio.run(T.learn(pool, 7, "bad key|x|y", "a", "b", ""))
    snap = (ROOT / "tests/miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "POST /api/miniapp/uch/contacts/{contact_id}/crm/next-step/used" in snap
