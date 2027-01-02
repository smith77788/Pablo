"""«О бизнесе»: неудача разбора называет настоящую причину и не теряет текст.

ЧТО ЛОМАЛОСЬ (23.12, скрин владельца). Шаг 2 мастера «Запуск менеджера»:
описание и ссылка на канал, «Дальше» — тост «ИИ сейчас не смог разобрать
описание, попробуйте ещё раз». Одна фраза на всё: ИИ не ответил, исчерпан
лимит, модель отказалась, ответ оборвался. Повтор не помогал, а описание
пропадало, и шаг не шёл дальше.

Две причины были в самом коде, а не в тексте владельца:
* 900 токенов на ответ: восемь вопросов и поля по-русски не влезали, JSON
  обрывался посреди faq и не разбирался, хотя модель всё сделала;
* 25 секунд на ответ бесплатной модели при тосте «займёт до минуты».

ЧТО ТЕПЕРЬ. Запас токенов и времени; оборванный JSON — одна повторная
попытка; отказ модели не повторяется и не обходится. Причина говорится
словами. Описание владельца, которое ИИ не разложил, сохраняется как есть в
«О компании» — переписывать его не нужно. Неразобранная ссылка не держит шаг.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from services import ai_gateway
from services import sales_setup as ss

TEXT = "Ивент-сервис: праздники под ключ, доставка декора и шаров по Москве."


def _replies(monkeypatch, *texts, limited=False):
    calls = []

    async def fake_chat(messages, **kw):
        assert kw["local_only"] is True
        calls.append(kw)
        t = texts[min(len(calls) - 1, len(texts) - 1)]
        r = ai_gateway.AiReply(text=t, provider="p", model="m")
        r.limited = limited
        return r

    monkeypatch.setattr(ai_gateway, "local_model_available", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", fake_chat)
    return calls


def test_the_answer_has_room_for_eight_questions(monkeypatch):
    calls = _replies(monkeypatch, '{"company_name": "Шары", "faq": []}')
    out = asyncio.run(ss.autofill(1, TEXT))
    assert out["fields"] == {"company_name": "Шары"}
    assert calls[0]["max_tokens"] >= 2000 and calls[0]["timeout"] >= 40


def test_a_cut_json_is_tried_once_more(monkeypatch):
    calls = _replies(monkeypatch, '{"company_name": "Шары", "faq": [{"q": "Доста',
                     '{"company_name": "Шары"}')
    assert asyncio.run(ss.autofill(1, TEXT))["fields"] == {"company_name": "Шары"}
    assert len(calls) == 2


def test_a_declined_text_is_not_retried_and_says_so(monkeypatch):
    calls = _replies(monkeypatch, "Извините, я не могу помочь с этим запросом.")
    with pytest.raises(ss.AutofillError) as e:
        asyncio.run(ss.autofill(1, TEXT))
    assert e.value.kind == "declined" and "отказался" in str(e.value)
    assert len(calls) == 1, "отказ модели не обходится повторами"


@pytest.mark.parametrize("limited,phrase", [
    (True, ai_gateway.LIMIT_MESSAGE),
    (False, "не отвечает"),
])
def test_no_answer_names_the_reason(monkeypatch, limited, phrase):
    _replies(monkeypatch, None, limited=limited)
    with pytest.raises(ss.AutofillError) as e:
        asyncio.run(ss.autofill(1, TEXT))
    assert e.value.kind == "unavailable" and phrase in str(e.value)


def test_the_old_catch_all_phrase_is_gone():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "services", "sales_setup.py"), encoding="utf-8").read()
    assert "попробуйте ещё раз" not in src


@pytest.mark.parametrize("kind", ["declined", "unavailable", "broken"])
def test_the_owners_words_are_kept(kind):
    out = ss.keep_own_words(TEXT, ss.AutofillError(kind, "причина"))
    assert out["fields"] == {"company_about": TEXT}
    assert out["faq"] == [] and out["failure"] == kind
    assert "как есть" in out["note"]


def test_the_wizard_keeps_going_past_a_link_it_could_not_read():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js = open(os.path.join(root, "mini_app", "screens", "sales_manager.js"),
              encoding="utf-8").read()
    i = js.index("if (val('wzLink')) {")
    block = js[i:js.index("if (file) {", i)]
    assert "try {" in block and "catch (e)" in block
    assert "if (d.note) toast(d.note);" in js
    # Разбор ждёт модель дольше общих 30 секунд экрана.
    for tail in ("/autofill', { method: 'POST'", "/learn', { method: 'POST'"):
        assert js.count(tail) >= 1
    assert js.count("timeoutMs: 120000") >= 3
