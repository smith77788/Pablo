"""После покупки: «как покупка», отзыв у всех, сигнал о недовольном тоне."""
from __future__ import annotations

import pathlib
from datetime import datetime, timedelta, timezone

from services import crm_aftercare as A
from services import crm_morning_plan, crm_next_step

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)


def _m(direction, days_ago, text="ок", source="relay"):
    return {"direction": direction, "at": (NOW - timedelta(days=days_ago)).isoformat(),
            "text": text, "source": source}


def test_unhappy_words():
    assert A.unhappy("Заказ пришёл, а он не работает!")
    assert A.unhappy("Это брак, верните деньги")
    assert A.unhappy("Где мой заказ? Неделю жду")
    assert A.unhappy("Больше не буду у вас заказывать")
    assert not A.unhappy("Вы не работаете в субботу?")
    assert not A.unhappy("Спасибо, всё супер, неплохо вышло")
    assert not A.unhappy("")
    long = A.unhappy("брак " + "х" * 400)
    assert long and len(long) <= A.QUOTE_MAX and long.endswith("…")


def test_phase_windows():
    assert A.phase(2) is None
    assert A.phase(3) == "check" and A.phase(6) == "check"
    assert A.phase(7) == "review" and A.phase(21) == "review"
    assert A.phase(22) is None and A.phase(None) is None


def test_for_messages():
    bought = NOW - timedelta(days=4)
    assert A.for_messages(bought, [], NOW) == {"kind": "check", "days": 4}
    # Мы уже писали после покупки (позже 2 дней) — спрашивать не надо.
    assert A.for_messages(bought, [_m("out", 1)], NOW) is None
    # Ответ бота-продавца не считается нашим сообщением.
    assert A.for_messages(bought, [_m("out", 1, source="bot")], NOW)["kind"] == "check"
    # Недовольство важнее, пока мы не ответили после него.
    got = A.for_messages(bought, [_m("in", 1, "Это брак")], NOW)
    assert got["kind"] == "unhappy" and got["quote"] == "Это брак"
    assert A.for_messages(bought, [_m("in", 2, "Это брак"), _m("out", 1)], NOW) is None
    # Сообщение до покупки не в счёт.
    assert A.for_messages(bought, [_m("in", 6, "Это брак")], NOW)["kind"] == "check"
    review = A.for_messages(NOW - timedelta(days=9), [_m("out", 6)], NOW)
    assert review == {"kind": "review", "days": 9}


def test_drafts_are_for_a_person_to_send():
    assert "любое мнение" in A.draft("review", "Анна") and "критика" in A.draft("review")
    assert "разберусь лично" in A.draft("unhappy", "Анна")
    assert A.draft("check").startswith("Здравствуйте!")
    text = A.unhappy_text("Анна <b>", "это <брак>")
    assert "&lt;брак&gt;" in text and "Анна &lt;b&gt;" in text


def test_next_step_puts_unhappy_first_and_asks_everyone_for_review():
    unhappy = crm_next_step.rule_step({"name": "Анна", "crm": {"stage": "won"}, "waiting": True,
                                       "after": {"kind": "unhappy", "quote": "брак", "days": 3}}, NOW)
    assert unhappy["action"] == "Разобраться с недовольством лично" and unhappy["message"]
    review = crm_next_step.rule_step({"name": "Анна", "crm": {"stage": "won"},
                                      "after": {"kind": "review", "days": 8}}, NOW)
    assert review["action"] == "Попросить отзыв" and "критика" in review["message"]


def test_morning_plan_lines():
    text = crm_morning_plan.plan_text({"unhappy": (1, ["Анна"]), "aftercheck": (2, ["Ира", "Оля"]),
                                       "review": (1, ["Петя"]), "ours": (0, [])})
    assert text.index("😟 Недовольны после покупки") < text.index("🙂 Спросить, как покупка")
    assert "⭐ Попросить отзыв у всех покупателей — 1: Петя" in text


def test_rules_and_no_ai():
    src = (ROOT / "services/crm_aftercare.py").read_text(encoding="utf-8")
    assert "ai_gateway" not in src
    assert "should_hold" in src and "ON CONFLICT DO NOTHING" in A._CLAIM_SQL
    assert "o.status <> 'cancelled'" in A._BUYER_SQL
    mig = (ROOT / "schema_v467_crm_aftercare.sql").read_text(encoding="utf-8")
    assert "crm_aftercare_marks" in mig and "unhappy_alert" in mig


def test_ai_economy_rules_first_and_cue_filter():
    from services import crm_promises
    assert crm_promises.has_cue("Оплачу завтра до 18:00")
    assert crm_promises.has_cue("А синее платье в размере M будет?")
    assert not crm_promises.has_cue("Спасибо, ок!")
    assert not crm_promises.has_cue("Здравствуйте")
    assert "Попросить отзыв" in crm_next_step.SURE_ACTIONS
    src = (ROOT / "services/crm_next_step.py").read_text(encoding="utf-8")
    assert "rule[\"action\"] in SURE_ACTIONS" in src and "_cache[key]" in src
