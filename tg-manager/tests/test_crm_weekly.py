"""«Совет директоров»: недельная сводка CRM."""
from __future__ import annotations

import pathlib

from services import crm_weekly as W

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_moves_count_this_and_last_week():
    m = W.summarize_moves([
        {"to_stage": "won", "this_week": True, "value": 1500, "currency": "UAH"},
        {"to_stage": "won", "this_week": True, "value": None, "currency": None},
        {"to_stage": "won", "this_week": False, "value": 900, "currency": "UAH"},
        {"to_stage": "lost", "this_week": True},
        {"to_stage": "lost", "this_week": False}])
    assert m == {"won": 2, "won_prev": 1, "lost": 1, "won_value": {"UAH": 1500.0}}


def test_digest_lines_and_empty_week():
    assert W.digest_text({}) is None
    t = W.digest_text({
        "moves": {"won": 2, "won_prev": 1, "lost": 1, "won_value": {"UAH": 1500.0}},
        "lost_why": [("Дорого", 3)], "bot": {"bot": 1}, "cold": {"UAH": 12000.0},
        "promises": {"kept": 4, "broken": 1}, "wishes": [{"item": "платье <M>", "n": 3}],
        "effect": ["Подсказка: выигрывают 20% против 8%"]})
    assert t.startswith("<b>Неделя в CRM</b>")
    assert "🏆 Выиграно: 2 на 1 500 UAH (+1 к прошлой неделе)" in t
    assert "Причины: Дорого (3)" in t and "🧊 Под угрозой: 12 000 UAH" in t
    assert "«платье &lt;M&gt;» — просили 3" in t and "выполнено 4, просрочено сейчас 1" in t


def test_monday_once_a_week_and_switch_off():
    assert "EXTRACT(ISODOW FROM NOW() AT TIME ZONE o.tz) = 1" in W._CLAIM_SQL
    assert "crm_weekly_digests.sent_week < EXCLUDED.sent_week" in W._CLAIM_SQL
    assert "NOT COALESCE(h.backfilled, FALSE)" in W._MOVES_SQL
    plan = (ROOT / "bot/handlers/crm_plan.py").read_text(encoding="utf-8")
    assert '"crmplan:weekoff", "crmplan:weekon"' in plan
    assert '_resilient("crm_weekly", _crm_weekly.run, pool, bot)' in (ROOT / "main.py").read_text(encoding="utf-8")
