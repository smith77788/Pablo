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
from types import SimpleNamespace

import pytest

from services import community_live as live


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture(autouse=True)
def isolated_clock_and_rate_limits(monkeypatch):
    # These tests exercise the reply path after its startup cooldown. Hosted
    # runners may have a cold monotonic clock; keep the test clock independent
    # of machine uptime without changing any production cooldown.
    monkeypatch.setattr(live, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    live.reset_rate_limits()
    yield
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

    async def fake(pool, com, question, *, task=None, min_score=0.0, exclude_message_id=None):
        seen["q"], seen["task"], seen["min_score"] = question, task, min_score
        seen["exclude"] = exclude_message_id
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
    assert res["parts"] and "\n\n".join(res["parts"]) == res["text"]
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


def test_fresh_host_clock_does_not_mute_first_answer(monkeypatch):
    """Часы monotonic считают от загрузки машины: на свежем контейнере они
    меньше паузы USER_COOLDOWN. Первый ответ в чате всё равно разрешён."""
    import time
    live.reset_rate_limits()
    monkeypatch.setattr(time, "monotonic", lambda: 5.0)
    assert live._rate_ok(77, 1)
    live._mark(77, 1)
    assert not live._rate_ok(77, 1)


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


# ── Регрессии: эхо на призыв к участникам и обрезанные ответы ────────────────

def test_call_to_people_is_not_a_question():
    """В группе владелец написал «Задайте какой-то вопрос по своему направлению
    в чате» — обращение к участникам. Слово «какой» в середине фразы делало его
    «вопросом», и бот отвечал эхом."""
    assert not live.is_question("Задайте какой-то вопрос по своему направлению в чате")
    assert not live.is_question("Сейчас делаю ИИ ответы, агент должен отвечать на любые вопросы в чате. "
                                "Давайте протестируем")
    assert not live.is_question("Давайте протестируем?")
    assert not live.is_question("Напишите, что думаете о новом разделе")
    assert not live.is_question("Поделитесь, какие сервисы используете")
    assert not live.is_question("Сегодня разберём, как прогревать аккаунты")
    # Настоящие вопросы по-прежнему вопросы.
    assert live.is_question("ребята, где взять прокси")
    assert live.is_question("Какие лимиты у бота на рассылку")
    assert live.is_question("кто-нибудь знает хороший сервис аналитики")
    assert live.is_question("а сколько стоит посев в канале")
    q = {"live_answers": True, "live_mode": "questions"}
    assert not live.should_consider("Задайте какой-то вопрос по своему направлению в чате", settings=q,
                                    bot_username="mybot", is_reply_to_bot=False)


def test_respond_excludes_the_incoming_message_from_sources(monkeypatch):
    """Входящее сообщение уже сохранено в обсуждения учётом активности; ответ
    не должен находить его как источник («Источники: 1. Обсуждение: МО»)."""
    seen = _fake_answer(monkeypatch, {"answer": "", "sources": [], "found": False})
    _run(live.respond(None, COM, text="как прогреть аккаунт?", chat_id=7, user_id=9,
                      bot_username="mybot", is_reply_to_bot=False, message_id=4242))
    assert seen["exclude"] == 4242


def test_respond_silent_when_model_cites_nothing(monkeypatch):
    """Модель ответила, но ни на что не сослалась («в источниках ответа нет») —
    на свободный вопрос в чате молчим, а не публикуем отписку."""
    _fake_answer(monkeypatch, {"answer": "В источниках ответа нет.", "ai": True, "found": True, "used": [],
                               "sources": [{"title": "Обсуждение: МО", "link": "https://t.me/c/1/2"}]})
    assert _run(live.respond(None, COM, text="как прогреть аккаунт?", chat_id=8, user_id=9,
                             bot_username="mybot", is_reply_to_bot=False)) is None


def test_long_answer_is_split_not_cut():
    """Длинный ответ не режется срезом: весь текст доходит, каждое сообщение
    влезает в лимит Telegram, HTML не рвётся."""
    import html
    import re
    para = "Первый пункт про лимиты Telegram & ботов <важно>. " * 60
    answer = (para + "\n\n") * 4 + "Последняя фраза ответа [1]."
    parts = live.format_answer({"answer": answer, "used": [1],
                                "sources": [{"title": "Лимиты", "link": "https://t.me/c/1/2"}]})
    assert len(parts) > 1
    assert all(len(p) <= 4096 for p in parts)
    plain = html.unescape(re.sub(r"<[^>]+>", "", "\n".join(parts)))
    assert "Последняя фраза ответа [1]." in plain and "Источники:" in parts[-1]
    assert re.sub(r"\s+", "", plain).count(re.sub(r"\s+", "", "Первый пункт про лимиты Telegram & ботов <важно>.")) == 240


def test_kb_messages_keep_whole_articles():
    """/kb лимиты: статьи раньше резались на 350 знаках («Лимиты Tel…»).
    Теперь текст статьи доходит целиком, длинная продолжается в следующем
    сообщении."""
    import html
    import re

    from services import community_brain as brain
    checklist = "Чек-лист запуска Telegram-бота\n\n" + "\n".join(
        f"• Пункт {i}: проверить настройку номер {i} и лимиты Telegram." for i in range(1, 20))
    huge = "Абзац о выборе поставщика. " * 400
    arts = [{"title": "Чек-лист запуска бота", "body": checklist},
            {"title": "Рекомендации по выбору поставщика", "body": huge},
            {"title": "Третья", "body": "Коротко."},
            {"title": "Четвёртая", "body": "Не показывается целиком."}]
    msgs = brain.kb_messages(arts, "лимиты")
    assert all(len(m) <= 4096 for m in msgs)
    joined = "\n".join(msgs)
    plain = html.unescape(re.sub(r"<[^>]+>", "", joined))
    assert "Пункт 19: проверить настройку номер 19 и лимиты Telegram." in plain
    assert plain.count("Абзац о выборе поставщика.") == 400
    assert "(продолжение)" in joined
    assert "Четвёртая" in plain and "Не показывается целиком." not in plain
    assert "…" not in plain


def test_split_plain_is_lossless_and_respects_escaping():
    import html

    from services import community_brain as brain
    text = "a&b <c> " * 2000
    parts = brain.split_plain(text, 500)
    assert all(len(html.escape(p)) <= 500 for p in parts)
    assert "".join(parts).replace(" ", "") == text.replace(" ", "")


def test_topic_root_is_not_a_reply_to_bot():
    """В теме форума reply_to_message — служебное «тема создана» от бота, который
    создал тему. Это не реплай боту: иначе бот отвечал бы на каждое сообщение
    во всех темах сообщества."""
    from types import SimpleNamespace as NS
    bot = NS(is_bot=True, username="InfraBot")
    root = NS(message_id=55, from_user=bot, forum_topic_created=NS(name="Реклама"))
    plain_in_topic = NS(reply_to_message=root, is_topic_message=True, message_thread_id=55)
    assert not live.replied_to_bot(plain_in_topic, "infrabot")
    # Даже если служебное поле не пришло — корень темы узнаётся по номеру.
    root2 = NS(message_id=55, from_user=bot, forum_topic_created=None)
    assert not live.replied_to_bot(NS(reply_to_message=root2, is_topic_message=True, message_thread_id=55),
                                   "infrabot")
    # Настоящий реплай на ответ бота в той же теме — обращение.
    answer = NS(message_id=77, from_user=bot, forum_topic_created=None)
    assert live.replied_to_bot(NS(reply_to_message=answer, is_topic_message=True, message_thread_id=55), "infrabot")
    # Реплай человеку или другому боту — нет.
    human = NS(message_id=78, from_user=NS(is_bot=False, username="anna"), forum_topic_created=None)
    assert not live.replied_to_bot(NS(reply_to_message=human, is_topic_message=True, message_thread_id=55),
                                   "infrabot")
    other = NS(message_id=79, from_user=NS(is_bot=True, username="otherbot"), forum_topic_created=None)
    assert not live.replied_to_bot(NS(reply_to_message=other, is_topic_message=False, message_thread_id=None),
                                   "infrabot")
    assert not live.replied_to_bot(NS(reply_to_message=None), "infrabot")


def test_local_model_unavailable_is_not_missing_knowledge(monkeypatch):
    _fake_answer(monkeypatch, {"answer": "", "found": True, "ai": False,
                               "sources": [{"title": "Внутренний материал", "body": "Только для базы"}]})
    com = {**COM, "ai_settings": {**COM["ai_settings"], "live_relay": True}}
    res = _run(live.respond(None, com, text="@mybot где инструкция?", chat_id=51, user_id=92,
                            bot_username="mybot", is_reply_to_bot=False))
    assert "материалы" in res["text"] and "недоступна" in res["text"]
    assert "Внутренний материал" not in res["text"] and "relay" not in res
    assert _run(live.respond(None, com, text="где инструкция?", chat_id=52, user_id=93,
                             bot_username="mybot", is_reply_to_bot=False)) is None


def test_explicit_reply_skips_topic_root():
    from types import SimpleNamespace as NS
    bot = NS(is_bot=True, username="InfraBot")
    root = NS(message_id=55, from_user=bot, forum_topic_created=NS(name="Реклама"))
    assert live.explicit_reply(NS(reply_to_message=root, is_topic_message=True, message_thread_id=55)) is None
    human = NS(message_id=78, from_user=NS(is_bot=False, username="anna"), forum_topic_created=None)
    assert live.explicit_reply(NS(reply_to_message=human, is_topic_message=True, message_thread_id=55)) is human
    assert live.explicit_reply(NS(reply_to_message=None)) is None


def test_trust_in_topic_without_reply_shows_own_profile(monkeypatch):
    """/trust в теме форума без ответа: раньше целью становился бот-создатель темы
    и человек получал «Ответьте /trust…» вместо своего профиля."""
    from types import SimpleNamespace as NS

    from bot.handlers import community_society as h
    from services import community_trust as trust

    replies, asked = [], []

    async def need(message, pool):
        return {"id": 1}

    async def profile(pool, cid, uid, viewer="member"):
        asked.append(uid)
        return {"uid": uid}

    monkeypatch.setattr(h, "_need", need)
    monkeypatch.setattr(trust, "profile", profile)
    monkeypatch.setattr(trust, "profile_text", lambda p: f"профиль {p['uid']}")

    async def reply(text, **kw):
        replies.append(text)

    bot = NS(id=1, is_bot=True, username="InfraBot")
    root = NS(message_id=55, from_user=bot, forum_topic_created=NS(name="Реклама"))
    me = NS(id=9, is_bot=False, username="anna")
    msg = NS(reply_to_message=root, is_topic_message=True, message_thread_id=55, from_user=me, reply=reply)
    _run(h.cmd_trust(msg, None))
    assert asked == [9] and replies == ["профиль 9"]
