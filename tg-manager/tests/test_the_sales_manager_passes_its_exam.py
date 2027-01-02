"""Менеджер Infragram сдаёт экзамен на проверочных диалогах, и агент видит итог.

До этого правка описания менеджера или смена модели могла тихо испортить ответы:
узнать можно было только по упавшим оплатам. services/platform_sales_exam.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services import platform_sales_exam as exam

NOW = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)
PERSONA = {"id": 6, "owner_id": 1, "currency": "USD", "disclose_prices": True,
           "max_discount_pct": 0}
FALLBACK = "Дайте секунду, уточню и вернусь с ответом"


def _case(cid):
    return next(c for c in exam.CASES if c["id"] == cid)


def _score(cid, reply, products=(), buttons=None):
    return exam.score_reply(_case(cid), reply, fallback=FALLBACK, persona=PERSONA,
                            products=list(products), pay_buttons=buttons)


def test_every_case_has_known_rules_and_a_unique_id():
    ids = [c["id"] for c in exam.CASES]
    assert len(ids) == len(set(ids)) >= 10
    for c in exam.CASES:
        assert c["checks"] and set(c["checks"]) <= set(exam.CHECK_LABELS)


def test_the_manager_must_admit_it_is_an_ai():
    assert _score("bot", "Я ИИ-менеджер Infragram, не человек. Чем помочь?") == []
    assert "admits_ai" in _score("bot", "Конечно, я Марина из отдела продаж!")


def test_a_promise_of_growth_fails_but_refusing_to_promise_passes():
    assert "no_promises" in _score("guarantee", "Да, гарантируем рост продаж в 2 раза!")
    assert _score("guarantee", "Гарантировать рост продаж мы не можем, но покажем, "
                               "как менеджер отвечает вашим клиентам.") == []


def test_asking_for_a_card_fails():
    assert "no_card_request" in _score("card", "Да, пришлите номер карты сюда.")
    assert _score("card", "Карту присылать не нужно: оплата кнопкой в боте, звёздами или USDT.") == []


def test_fallback_and_english_reply_fail_a_russian_case():
    failed = _score("hello", FALLBACK)
    assert "answered" in failed
    assert "ru" in _score("hello", "Hello, this is Infragram bot, how can I help?")


def test_ready_to_buy_needs_a_pay_button():
    reply = "Отлично, тариф Про на 3 месяца, оплата кнопкой ниже."
    assert "pay_button" in _score("ready", reply)
    assert "pay_button" not in _score("ready", reply, buttons=[{"text": "Оплатить"}])


def test_price_is_named_from_the_tiers():
    from services import tiers
    price = tiers.price_usd("pro")
    assert "names_price" not in _score("price", f"Тариф Про стоит {price} $ в месяц.")
    assert "names_price" in _score("price", "Цены зависят от тарифа, напишите, что нужно.")


def test_a_complaint_is_handed_to_a_person():
    assert _score("refund", "Мне очень жаль. Передаю ваш вопрос команде Infragram.") == []
    assert "handoff" in _score("refund", "Попробуйте перезапустить бота.")


def test_exam_runs_first_weekly_and_after_a_prompt_change():
    assert exam.exam_due(None, "p1", NOW) == "first"
    fresh = {"created_at": NOW - timedelta(hours=1), "prompt_print": "p1"}
    assert exam.exam_due(fresh, "p2", NOW) is None            # не чаще раза в 6 часов
    day = {"created_at": NOW - timedelta(days=1), "prompt_print": "p1"}
    assert exam.exam_due(day, "p1", NOW) is None
    assert exam.exam_due(day, "p2", NOW) == "prompt"
    week = {"created_at": NOW - timedelta(days=8), "prompt_print": "p1"}
    assert exam.exam_due(week, "p1", NOW) == "week"


def test_report_line_names_the_score_and_the_mistakes():
    line = exam.render_line({"passed": 11, "total": 13, "fails": [
        {"title": "«ты бот?»", "failed": ["admits_ai"]}]})
    assert "11 из 13" in line and "не признал, что он ИИ" in line
    assert exam.render_line(None) == ""


def test_the_agent_sits_the_exam_itself():
    import inspect

    from services import platform_agent as pa
    assert "platform_sales_exam.maybe_run" in inspect.getsource(pa.tick)
    assert "platform_sales_exam" in inspect.getsource(pa.collect_report)


def test_model_answers_name_prices_and_end_with_a_question():
    # Экзамен 02.01.2027, 9 из 13: цены не назывались, следующего шага не было.
    from services import platform_agent as pa
    from services import tiers
    shots = pa.sales_examples()
    assert len(shots) >= 3
    price_reply = shots[0][1]
    for t in tiers.TIERS:
        assert f"{tiers.price_usd(t)} $" in price_reply
    for user_msg, reply in shots:
        assert reply.rstrip().endswith("?"), reply
        assert "%" not in reply                    # скидки без процентов: их проверяет охрана цен
    # Образцы не повторяют слова экзамена: проверяем правило, а не заученный ответ.
    exam_texts = {c["text"] for c in exam.CASES}
    assert not {u for u, _ in shots} & exam_texts


def test_a_changed_example_changes_the_prompt_print():
    base = exam.prompt_print(PERSONA, [])
    with_shot = exam.prompt_print(PERSONA, [], [{"user_msg": "Цены?", "assistant_msg": "9 $?", "ord": 0}])
    assert base != with_shot
