"""Кнопки под приветствием новичка в сообществе.

Владелец (27.12.2026), со скриншотом приветствия Infragram Society, где были
только «Правила» и «Представиться»: «Думаю что кнопок для нового пользователя
мало, можно добавить ещё максимально полезные».

Что стережётся:
  • у Society по умолчанию восемь кнопок: разделы (правила, знакомства,
    маркетплейс, вакансии, база знаний) и действия (мой профиль, найти
    специалиста, все команды);
  • сообщество, где остался нетронутый старый набор из двух кнопок, получает
    новый без правки владельцем; свой набор владельца не трогается;
  • кнопка-действие — это callback, и нажавший видит подсказку только сам:
    в чат ничего не уходит;
  • при выключенных командах бота кнопок-действий нет — подсказка про команды
    была бы неправдой;
  • раздела нет в группе — кнопки на него нет.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import pytest

from services import community_templates as ct
from services import community_welcome as cw

CHAT = -1001234567890
THREADS = {"hq": 7, "networking": 9, "marketplace": 11, "jobs": 13, "kb": 15}


def test_society_ships_eight_useful_buttons():
    society = next(t for t in ct.builtin_templates() if t["key"] == "infragram_society")
    w = ct.validate_config(society)["welcome"]
    targets = [b["target"] for b in w["buttons"]]
    assert len(targets) == 8
    for t in ("section:hq", "section:networking", "do:profile", "do:find",
              "section:marketplace", "section:jobs", "section:kb", "do:help"):
        assert t in targets, t


def test_every_template_offers_more_than_rules():
    for t in ct.builtin_templates():
        w = ct.validate_config(t)["welcome"]
        assert len(w["buttons"]) >= 3, t["key"]
        assert any(b["target"] == "do:profile" for b in w["buttons"]), t["key"]


def test_untouched_old_pair_is_upgraded_but_owner_set_is_kept():
    w = cw.normalize({"steps": [], "buttons": cw.LEGACY_BUTTONS})
    assert [b["target"] for b in w["buttons"]] == [b["target"] for b in cw.DEFAULT_BUTTONS]
    own = [{"text": "📌 Правила", "target": "section:hq"},
           {"text": "Наш сайт", "target": "https://example.com"}]
    assert cw.normalize({"steps": [], "buttons": own})["buttons"] == own
    # Одна кнопка «Правила» — тоже выбор владельца, не апгрейдим.
    one = [{"text": "📌 Правила", "target": "section:hq"}]
    assert cw.normalize({"steps": [], "buttons": one})["buttons"] == one


def test_unknown_action_is_dropped_and_limit_is_eight():
    w = cw.normalize({"steps": [], "buttons": [{"text": "x", "target": "do:hack"}]
                      + [{"text": f"b{i}", "target": "do:help"} for i in range(12)]})
    assert all(b["target"] == "do:help" for b in w["buttons"])
    assert len(w["buttons"]) == cw.MAX_BUTTONS == 8


def test_buttons_resolve_to_links_and_actions():
    out = cw.resolve_buttons({"steps": [], "buttons": cw.DEFAULT_BUTTONS}, chat_id=CHAT, threads=THREADS)
    assert out[0] == {"text": "📌 Правила", "url": "https://t.me/c/1234567890/7"}
    assert {"text": "👤 Мой профиль", "action": "profile"} in out
    assert {"text": "❓ Все команды", "action": "help"} in out
    assert len(out) == 8
    # Раздела «Вакансии» в группе нет — кнопки тоже нет.
    out = cw.resolve_buttons({"steps": [], "buttons": cw.DEFAULT_BUTTONS}, chat_id=CHAT,
                             threads={k: v for k, v in THREADS.items() if k != "jobs"})
    assert not any(b["text"] == "💼 Вакансии" for b in out)


def test_actions_disappear_when_bot_commands_are_off():
    out = cw.resolve_buttons({"steps": [], "buttons": cw.DEFAULT_BUTTONS}, chat_id=CHAT,
                             threads=THREADS, commands=False)
    assert out and all("url" in b for b in out)


def test_keyboard_two_per_row_with_callbacks():
    out = cw.resolve_buttons({"steps": [], "buttons": cw.DEFAULT_BUTTONS}, chat_id=CHAT, threads=THREADS)
    kb = cw.keyboard(out)["inline_keyboard"]
    assert [len(r) for r in kb] == [2, 2, 2, 2]
    flat = [b for r in kb for b in r]
    assert {"text": "👤 Мой профиль", "callback_data": "cbw:profile"} in flat
    assert all(len(b.get("callback_data", "").encode()) <= 64 for b in flat)


def test_popup_texts_fit_telegram_limit_and_say_what_to_type():
    for key in cw.ACTIONS:
        for profile in (None, {"specialization": "трафик", "company": "Х" * 300}):
            t = cw.action_text(key, profile=profile, specialists=120)
            assert 0 < len(t) <= 200, key
    assert "/me" in cw.action_text("profile") and "пуст" in cw.action_text("profile")
    assert "трафик" in cw.action_text("profile", profile={"specialization": "трафик"})
    assert "/find" in cw.action_text("find", specialists=5) and "5" in cw.action_text("find", specialists=5)
    assert "/offer" in cw.action_text("offer") and "/kb" in cw.action_text("kb")


def test_send_welcome_builds_link_and_callback_buttons():
    pytest.importorskip("aiogram.types")
    sent = {}

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            sent.update(kw)
            return "ok"

    settings = {"welcome_buttons": [{"text": "📌 Правила", "url": "https://t.me/c/1/7"},
                                    {"text": "👤 Мой профиль", "action": "profile"}]}
    asyncio.run(cw.send_welcome(Bot(), -5, "hi", settings))
    row = sent["reply_markup"].inline_keyboard[0]
    assert row[0].url == "https://t.me/c/1/7" and row[1].callback_data == "cbw:profile"


# ── Нажатие ──────────────────────────────────────────────────────────────────

class _Pool:
    def __init__(self, profile=None, count=0):
        self.profile = profile
        self.count = count
        self.asked = []

    async def fetchrow(self, q, *a):
        self.asked.append(a)
        return self.profile

    async def fetchval(self, q, *a):
        return self.count


def _press(data, chat_id=CHAT, uid=501):
    answers = []

    async def _answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    return NS(data=data, from_user=NS(id=uid), answer=_answer,
              message=NS(chat=NS(id=chat_id))), answers


@pytest.fixture
def H(monkeypatch):
    pytest.importorskip("aiogram.types")
    import bot.handlers.community_welcome_actions as mod
    from services import community_builder as cb

    async def _com(pool, chat_id):
        return {"id": 3, "config": {}} if chat_id == CHAT else None

    monkeypatch.setattr(cb, "community_by_chat", _com)
    return mod


def test_profile_button_shows_the_pressers_own_profile_privately(H):
    pool = _Pool(profile={"specialization": "закупка трафика", "company": "", "about": ""})
    cb, answers = _press("cbw:profile")
    asyncio.run(H.cb_welcome_action(cb, pool))
    assert pool.asked == [(3, 501)]                 # профиль именно нажавшего
    text, alert = answers[0]
    assert alert is True and "закупка трафика" in text


def test_find_button_counts_specialists(H):
    cb, answers = _press("cbw:find")
    asyncio.run(H.cb_welcome_action(cb, _Pool(count=42)))
    assert "42" in answers[0][0] and answers[0][1] is True


def test_button_outside_a_community_is_refused(H):
    cb, answers = _press("cbw:help", chat_id=-100999)
    asyncio.run(H.cb_welcome_action(cb, _Pool()))
    assert answers == [("Эта кнопка устарела.", True)]
    cb, answers = _press("cbw:nope")
    asyncio.run(H.cb_welcome_action(cb, _Pool()))
    assert answers[0][1] is True


def test_router_is_registered():
    import pathlib
    src = pathlib.Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    assert "community_welcome_actions_handler.router" in src
