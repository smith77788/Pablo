"""Жизненные поводы: дату берём только из слов самого клиента о себе."""
from datetime import date, datetime, timezone
from pathlib import Path

from services import crm_life_events as le
from services.crm_morning_plan import plan_text
from services.crm_next_step import SURE_ACTIONS, rule_step


def _kinds(text):
    return [(x["kind"], x["month"], x["day"]) for x in le.parse(text)]


def test_parse_own_birthday_words_and_digits():
    assert _kinds("У меня день рождения 12 марта") == [("birthday", 3, 12)]
    assert _kinds("мой др 05.07, кстати") == [("birthday", 7, 5)]
    assert _kinds("Наша годовщина 14 февраля") == [("anniversary", 2, 14)]


def test_parse_ignores_other_people_and_bad_dates():
    assert le.parse("у мамы день рождения 12 марта") == []
    assert le.parse("у меня завтра день рождения у мужа, 3 мая") == []
    assert le.parse("день рождения 3 мая") == []
    assert le.parse("у меня день рождения 30 февраля") == []
    assert le.parse("") == [] and le.parse(None) == []


def test_next_date_rolls_to_next_year():
    assert le.next_date(3, 12, date(2026, 3, 10)) == date(2026, 3, 12)
    assert le.next_date(1, 2, date(2026, 12, 30)) == date(2027, 1, 2)


def test_rule_step_offers_congratulation_draft():
    ctx = {"name": "Оля", "crm": {}, "occasion": {"kind": "birthday", "date": date(2026, 3, 12), "days": 2}}
    step = rule_step(ctx, datetime(2026, 3, 10, tzinfo=timezone.utc))
    assert step["action"] == "Поздравить клиента" and "Оля" in step["message"]
    assert "Поздравить клиента" in SURE_ACTIONS


def test_morning_plan_line():
    text = plan_text({"occasion": (1, ["Оля (день рождения 12.03)"])})
    assert text and "🎉 Повод поздравить — 1: Оля (день рождения 12.03)" in text


def test_no_ai_and_runs_in_main():
    src = Path(le.__file__).read_text()
    assert "anthropic" not in src and "ai_client" not in src
    assert "crm_life_events" in (Path(le.__file__).parents[1] / "main.py").read_text()
