"""CRM понимает, чем клиент ответил на предложение.

Владелец 27.12.2026: «ИИ всё ещё слабо понимает диалоги». С ночи 27.12
сводку писали правила, а они видели только цены, оплату и прощание:
«подумаю», «дороговато», «беру» и «уже сделал в другом месте» одинаково
вели к «Ответить на последнее сообщение», а цену «Монтаж — 4500.» не
замечали вовсе. Те же факты уходят модели строкой «посчитано программой»,
поэтому они важны и когда отвечает ИИ.

Диалоги — синтетические, похожие на настоящие: имён, телефонов и адресов
реальных клиентов здесь нет.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from services import crm_next_step as ns
from services import crm_step_templates as tpl

NOW = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)


def M(who, text, days=0, mins=0):
    return {"direction": "in" if who == "К" else "out", "text": text, "source": "vault",
            "at": (NOW - timedelta(days=days, minutes=mins)).isoformat()}


def ctx(msgs, stage="proposal"):
    last_in = next((m for m in reversed(msgs) if m["direction"] == "in"), {})
    return {"name": "Клиент", "crm": {"stage": stage, "last_interaction_at": msgs[-1]["at"]},
            "facts": ns.dialog_facts(msgs), "waiting": msgs[-1]["direction"] == "in",
            "last_in": last_in.get("text", ""), "transcript": ns.transcript(msgs)}


CASES = [
    ("цена, не сложилось, тёплое прощание", [
        M("К", "Здравствуйте, сколько стоит чистка дивана?", 1, 60),
        M("М", "Добрый день! Диван трёхместный — 1500 грн, с выездом.", 1, 55),
        M("К", "Жаль, пока дороговато для меня. Спасибо большое, хорошего дня!", 1, 40),
        M("М", "И вам хорошего дня, обращайтесь!", 1, 39)],
     "Дружески напомнить о себе позже", "просит дешевле"),
    ("получил цену, обещал подумать", [
        M("К", "Интересует курс по таргету", 2, 90),
        M("М", "Курс 6 недель, 2400 ₽ в месяц.", 2, 85),
        M("К", "Понял, подумаю и напишу", 2, 80)],
     "Дать время и напомнить о себе", "взял время подумать"),
    ("торгуется с вопросом", [
        M("К", "Сколько за установку кондиционера?", 0, 30),
        M("М", "Монтаж под ключ — 4500.", 0, 25),
        M("К", "Дороговато. А дешевле никак?", 0, 20)],
     "Ответить на вопрос о цене", "просит дешевле"),
    ("согласился, спрашивает куда платить", [
        M("К", "Есть торт на 2 кг к субботе?", 0, 40),
        M("М", "Есть! Медовик 2 кг — 1200.", 0, 35),
        M("К", "Отлично, беру. Куда переводить?", 0, 30)],
     "Оформить то, на что клиент согласился", "согласился"),
    ("отказался: сделал в другом месте", [
        M("К", "Сколько стоит ремонт экрана?", 3, 60),
        M("М", "3200, сделаем за час.", 3, 55),
        M("К", "Спасибо, уже сделал в другом месте", 3, 10)],
     "Поблагодарить и не давить", "отказался"),
    ("мы предложили, клиент молчит пятый день", [
        M("К", "Нужен логотип для кофейни", 5, 120),
        M("М", "Сделаем за 3 дня, 900 $.", 5, 110),
        M("М", "Могу сделать за 800 $, если начнём до пятницы.", 5, 90)],
     "Напомнить о своём предложении", "Цены в переписке"),
    ("сначала подумаю, потом беру", [
        M("М", "Абонемент на месяц — 1800.", 1, 60), M("К", "Подумаю", 1, 50),
        M("К", "Всё, давайте оформлять, беру абонемент", 0, 20)],
     "Оформить то, на что клиент согласился", "согласился"),
    ("«не дорого» — не торг", [
        M("М", "Стрижка с укладкой — 700.", 0, 40),
        M("К", "Это не дорого, записывайте меня на пятницу", 0, 30)],
     "Оформить то, на что клиент согласился", "согласился"),
]


@pytest.mark.parametrize("name,msgs,action,brief_has", CASES, ids=[c[0] for c in CASES])
def test_the_step_follows_what_the_client_answered(name, msgs, action, brief_has):
    c = ctx(msgs)
    assert ns.rule_step(c, NOW)["action"] == action
    assert any(brief_has in line for line in ns.rule_brief(c, NOW)), ns.rule_brief(c, NOW)


@pytest.mark.parametrize("name,msgs,action,brief_has", CASES, ids=[c[0] for c in CASES])
def test_the_model_gets_the_same_facts(name, msgs, action, brief_has):
    _system, user = ns.build_prompt(ctx(msgs), NOW)
    counted = user.split("По переписке (посчитано программой):\n")[1].split("\n\n")[0]
    assert brief_has in counted
    assert msgs[-1]["text"][:20] in user, "переписка целиком у модели"


@pytest.mark.parametrize("text", [
    "Медовик 2 кг — 1200.", "Монтаж под ключ — 4500", "Абонемент — 1800, без доставки"])
def test_a_price_after_a_dash_is_a_price(text):
    assert ns.dialog_facts([M("М", text)])["prices"]


@pytest.mark.parametrize("text", [
    "Звоните 10-15 минут после обеда", "Дом 12 — подъезд 3"])
def test_a_range_or_an_address_is_not_a_price(text):
    assert not ns.dialog_facts([M("М", text)])["prices"]


@pytest.mark.parametrize("text,kind", [
    ("Спасибо, а не нужно ли предоплату?", None),
    ("Мне не надо доставку, заберу сам", None),
    ("Уже купил у вас в прошлый раз, хочу ещё два", None),
    ("Дорогая Анна, подскажите размер", None),
    ("Беру паузу до понедельника", "thinking"),
    ("Не нужно, спасибо", "refused"),
    ("Уже не актуально", "refused"),
    ("Нашёл дешевле у других", "refused"),
    ("Скидка будет?", "objection"),
    ("Хорошо, согласен", "agreed"),
])
def test_everyday_phrases_are_not_misread(text, kind):
    got = ns.dialog_facts([M("М", "Цена — 500."), M("К", text)])["client"]
    assert (got or {}).get("kind") == kind, got


def test_a_question_after_thinking_is_still_answered():
    c = ctx([M("М", "Курс — 2400."), M("К", "Подумаю. А рассрочка есть?")])
    assert ns.rule_step(c, NOW)["action"] == "Ответить на последнее сообщение"


def test_words_dependent_steps_never_take_a_canned_template():
    for action in ("Ответить на вопрос о цене", "Оформить то, на что клиент согласился"):
        assert tpl.situation({"crm": {"stage": "proposal"}}, {"action": action}) is None


def test_phone_digits_do_not_reach_the_client_line():
    f = ns.dialog_facts([M("М", "Цена — 500."), M("К", "Беру, мой номер +380 50 123 45 67")])
    assert "123 45" not in ns._client_line(f)
