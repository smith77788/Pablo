"""Повторные продажи: ритм, «пора повторить», подписка, повод вернуть."""
from __future__ import annotations

import pathlib
from datetime import datetime, timedelta, timezone

from services import crm_next_step
from services import crm_repeat as R

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def _ago(*days):
    return [NOW - timedelta(days=d) for d in days]


def test_rhythm_and_state():
    assert R.rhythm(_ago(10)) is None
    r = R.rhythm(_ago(88, 58, 29))
    assert r["every_days"] == 30 and r["regular"] and R.state(r, NOW) == "due"
    assert R.state(R.rhythm(_ago(150, 140)), NOW) == "gone"
    assert R.state(R.rhythm(_ago(40, 10)), NOW) is None
    # Покупки в один день — одна.
    assert R.rhythm([NOW - timedelta(days=5, hours=2), NOW - timedelta(days=5, hours=1)]) is None
    assert not R.rhythm(_ago(100, 60, 50))["regular"]


def test_drafts_and_wish_match():
    r = R.rhythm(_ago(88, 58, 29))
    assert "раз в 30 дн." in R.draft("Анна", r) and "напоминать" in R.draft("Анна", r)
    assert "«платье M» — теперь есть" in R.draft("", r, "«платье M»")
    assert R.wish_matches("платье M", "Платье M синее")
    assert not R.wish_matches("синее платье и сумка кожаная", "Платье M синее")


def test_next_step_offers_repeat_with_a_draft():
    r = R.rhythm(_ago(88, 58, 29))
    step = crm_next_step.rule_step({"name": "Анна", "crm": {"stage": "won"},
                                    "repeat": {"state": "due", "rhythm": r}}, NOW)
    assert step["action"] == "Предложить регулярную доставку" and step["message"]
    back = crm_next_step.rule_step({"name": "Ира", "crm": {"stage": "won"},
                                    "repeat": {"state": "gone", "rhythm": r, "reason": "«платье M»"}}, NOW)
    assert back["action"] == "Вернуть клиента: есть повод" and "«платье M»" in back["message"]


def test_sources_and_plan_lines():
    assert "o.status <> 'cancelled'" in R.PURCHASES_SQL
    assert "NOT COALESCE(h.backfilled, FALSE)" in R.PURCHASES_SQL
    plan = (ROOT / "services/crm_morning_plan.py").read_text(encoding="utf-8")
    assert '"repeat_due"' in plan and '("comeback", "↩️ Есть повод вернуть")' in plan
