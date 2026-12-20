"""Живой агент сообщества: отбор, темп, ответ — без базы и без модели.

Проверяем:
  1. Распознавание вопроса и решение «стоит ли отвечать» по режиму и обращению.
  2. Темп: пауза на чат и человека, потолок в час.
  3. respond: молчит без источника, отвечает по базе, обращение к боту
     получает честный ответ даже при пустой базе.
  4. Настройки: live_answers/live_mode переживают clean_settings; выключено
     по умолчанию.
"""
from __future__ import annotations

import asyncio

import pytest

from services import community_live as live


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def setup_function(_):
    live.reset_rate_limits()


def test_is_question():
    assert live.is_question("как прогреть аккаунт?")
    assert live.is_question("Сколько стоит посев")
    assert live.is_question("подскажите, где взять прокси")
    assert not live.is_question("всем привет")
    assert not live.is_question("ок")
    assert not live.is_question("")


def test_should_consider_modes():
    off = {"live_answers": False, "live_mode": "questions"}
    assert not live.should_consider("как дела?", settings=off, bot_username="b", is_reply_to_bot=False)
    ment = {"live_answers": True, "live_mode": "mentions"}
    assert not live.should_consider("как прогреть аккаунт?", settings=ment, bot_username="mybot",
                                    is_reply_to_bot=False)
    assert live.should_consider("эй @mybot как дела", settings=ment, bot_username="mybot",
                                is_reply_to_bot=False)
    assert live.should_consider("а ты что думаешь", settings=ment, bot_username="mybot",
                                is_reply_to_bot=True)
    q = {"live_answers": True, "live_mode": "questions"}
    assert live.should_consider("как прогреть аккаунт?", settings=q, bot_username="mybot",
                                is_reply_to_bot=False)
    assert not live.should_consider("просто сообщение без вопроса", settings=q, bot_username="mybot",
                                    is_reply_to_bot=False)


def test_rate_limits():
    assert live._rate_ok(1, 10, now=100.0)
    live._mark(1, 10, now=100.0)
    assert not live._rate_ok(1, 10, now=110.0)              # пауза чата (10с < 25)
    assert not live._rate_ok(1, 11, now=120.0)              # ещё пауза чата (20с < 25)
    assert live._rate_ok(1, 11, now=130.0)                  # чат отпустил (30с), другой человек
    live._mark(1, 11, now=130.0)
    assert not live._rate_ok(1, 10, now=180.0)              # тот же человек — пауза 90с (80с < 90)
    # Потолок в час.
    live.reset_rate_limits()
    base = 1000.0
    for i in range(live.HOURLY_CAP):
        t = base + i * (live.CHAT_COOLDOWN + 1)
        assert live._rate_ok(2, 100 + i, now=t)
        live._mark(2, 100 + i, now=t)
    t = base + live.HOURLY_CAP * (live.CHAT_COOLDOWN + 1)
    assert not live._rate_ok(2, 999, now=t)


COM = {"id": 1, "owner_id": 7, "tg_chat_id": -100123, "ai_settings": {"live_answers": True, "live_mode": "questions"}}


def _fake_answer(monkeypatch, result):
    from services import community_brain
    seen = {}

    async def fake(pool, com, question, *, task=None, min_score=0.0):
        seen["q"], seen["task"], seen["min_score"] = question, task, min_score
        return result
    monkeypatch.setattr(community_brain, "answer", fake)
    return seen


def test_respond_silent_without_source(monkeypatch):
    _fake_answer(monkeypatch, {"answer": "", "sources": [], "found": False})
    res = _run(live.respond(None, COM, text="как прогреть аккаунт?", chat_id=5, user_id=9,
                            bot_username="mybot", is_reply_to_bot=False))
    assert res is None


def test_respond_answers_with_sources(monkeypatch):
    seen = _fake_answer(monkeypatch, {"answer": "Грей три дня [1].", "ai": True, "found": True, "used": [1],
                                      "sources": [{"title": "Прогрев", "link": "https://t.me/c/1/2"}]})
    res = _run(live.respond(None, COM, text="как прогреть аккаунт?", chat_id=5, user_id=9,
                            bot_username="mybot", is_reply_to_bot=False))
    assert res and res["parse_mode"] == "HTML" and "Грей три дня" in res["text"] and "Прогрев" in res["text"]
    from services import ai_gateway
    assert seen["task"] == ai_gateway.TASK_CUSTOMER and seen["min_score"] == live.MIN_SCORE
    # Второй вопрос того же человека сразу — молчим из-за темпа.
    assert _run(live.respond(None, COM, text="а ещё вопрос?", chat_id=5, user_id=9,
                             bot_username="mybot", is_reply_to_bot=False)) is None


def test_addressed_empty_base_gets_honest_reply(monkeypatch):
    seen = _fake_answer(monkeypatch, {"answer": "", "sources": [], "found": False})
    res = _run(live.respond(None, COM, text="@mybot сколько стоит?", chat_id=6, user_id=9,
                            bot_username="mybot", is_reply_to_bot=False))
    assert res and "базе знаний" in res["text"] and res["parse_mode"] is None
    assert seen["min_score"] == 0.0 and seen["q"] == "сколько стоит?"


def test_strip_mention():
    assert live.strip_mention("@mybot как дела", "mybot") == "как дела"
    assert live.strip_mention("без упоминания", "mybot") == "без упоминания"


def test_settings_roundtrip():
    from services import community_ai as cai
    assert cai.DEFAULT_SETTINGS["live_answers"] is False
    s = cai.clean_settings({"live_answers": True, "live_mode": "questions"}, {})
    assert s["live_answers"] is True and s["live_mode"] == "questions"
    s2 = cai.clean_settings({"live_mode": "bogus"}, s)
    assert s2["live_mode"] == "questions"            # мусор отброшен, прежнее сохранено
