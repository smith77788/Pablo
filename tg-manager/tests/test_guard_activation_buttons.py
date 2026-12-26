"""Кнопки поста «Модератор активирован» — от нажатия до сохранённой настройки.

Цепочка: бот стал админом → один оформленный пост (sendRichMessage, формат
публикаций ИИ) → админ жмёт кнопку → проверка, что он админ ЭТОГО чата →
настройка сохранена → пост перерисован. Не-админ получает вежливый отказ, и
ничего не меняется. Смена прав уже-админа больше не шлёт пост повторно.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("aiogram.exceptions")

import bot.handlers.chat_guard as G  # noqa: E402
import bot.handlers.chat_guard_activation as H  # noqa: E402
from services import chat_guard as cg  # noqa: E402

CHAT = -1001234567890
ADMIN = 111
STRANGER = 222
BOT_ID = 42


class _Tg:
    def __init__(self):
        self.calls = []

    async def call(self, method, **params):
        self.calls.append((method, params))
        return {"message_id": 77}


class _Bot:
    def __init__(self, *, can_restrict=True):
        self.id = BOT_ID
        self.token = "test-token"
        self.sent = []
        self._can_restrict = can_restrict

    async def get_chat_member(self, chat_id, user_id):
        if user_id == BOT_ID:
            return NS(status="administrator", can_delete_messages=True,
                      can_restrict_members=self._can_restrict)
        return NS(status="administrator" if user_id == ADMIN else "member")

    async def get_me(self):
        return NS(username="guardbot")

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        return NS(message_id=900)


class _Store:
    """guard_chats одной строкой в памяти (через chat_guard.get_chat/set/toggle)."""

    def __init__(self, settings=None, active=True):
        self.settings = json.dumps(settings or {})
        self.active = active

    async def fetchrow(self, q, *a):
        if "INSERT INTO guard_chats" in q:
            self.active = True
        return {"id": 1, "owner_id": ADMIN, "chat_id": CHAT, "title": "Мой чат", "username": "",
                "is_active": self.active, "settings": self.settings}

    async def execute(self, q, chat_id, settings_json=None):
        if settings_json is not None:
            self.settings = settings_json


@pytest.fixture
def tg(monkeypatch):
    fake = _Tg()

    @contextlib.asynccontextmanager
    async def _fake(bot):
        yield fake

    monkeypatch.setattr(H, "_main_bot_tg", _fake)
    return fake


def _event(old_status, *, old_restrict=True, new_restrict=True):
    member = NS(status="administrator", can_delete_messages=True, can_restrict_members=new_restrict)
    old = NS(status=old_status, can_delete_messages=True, can_restrict_members=old_restrict)
    return NS(chat=NS(id=CHAT, type="supergroup", title="Мой чат", username="mych"),
              from_user=NS(id=ADMIN), new_chat_member=member, old_chat_member=old)


def test_promotion_sends_one_rich_post_with_buttons(tg):
    bot = _Bot()
    asyncio.run(G.on_my_status(_event("left"), bot, _Store()))
    assert [m for m, _ in tg.calls] == ["sendRichMessage"]
    params = tg.calls[0][1]
    assert params["chat_id"] == CHAT
    h = params["rich_message"]["html"]
    assert "<h1>🛡 Модератор активирован</h1>" in h
    expected = H.GuardCb(action="wset", chat_id=CHAT, key="captcha").pack()
    assert f'data="{expected}"' in h
    assert bot.sent == []   # старый текстовый пост больше не уходит


def test_rights_change_of_an_admin_bot_does_not_repeat_the_post(tg):
    """Регресс: пост активации уходил заново при каждой правке прав бота."""
    bot = _Bot()
    asyncio.run(G.on_my_status(_event("administrator"), bot, _Store()))
    assert tg.calls == [] and bot.sent == []


def test_lost_right_gets_a_short_note_instead_of_the_post(tg):
    bot = _Bot()
    asyncio.run(G.on_my_status(_event("administrator", new_restrict=False), bot, _Store()))
    assert tg.calls == []
    assert len(bot.sent) == 1 and "блокировка пользователей" in bot.sent[0][1]


def _press(action, key="", uid=ADMIN, chat_id=CHAT, text=None):
    answers = []

    async def _answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    cb = NS(from_user=NS(id=uid), answer=_answer,
            message=NS(chat=NS(id=CHAT, title="Мой чат"), message_id=55, text=text))
    return cb, H.GuardCb(action=action, chat_id=chat_id, key=key), answers


def test_admin_press_saves_setting_and_redraws_post(tg):
    store, bot = _Store(), _Bot()
    cb, data, answers = _press("wset", "captcha")
    asyncio.run(H.cb_welcome_toggle(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["captcha"] is True
    assert answers == [("Капча: включено ✅", False)]
    method, params = tg.calls[0]
    assert method == "editMessageText" and params["message_id"] == 55
    assert "✅ Капча" in params["rich_message"]["html"]


def test_classic_post_is_redrawn_as_classic(tg):
    store, bot = _Store(), _Bot()
    cb, data, _ = _press("wset", "antiflood", text="🛡 Модератор активирован")
    asyncio.run(H.cb_welcome_toggle(cb, data, bot, store))
    params = tg.calls[0][1]
    assert "rich_message" not in params and params["parse_mode"] == "HTML"


def test_non_admin_press_changes_nothing(tg):
    store, bot = _Store(), _Bot()
    cb, data, answers = _press("wset", "captcha", uid=STRANGER)
    asyncio.run(H.cb_welcome_toggle(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["captcha"] is False
    assert answers and answers[0][1] is True and "только для админов" in answers[0][0]
    assert tg.calls == []


def test_button_from_another_chat_is_refused(tg):
    store, bot = _Store(), _Bot()
    cb, data, answers = _press("wset", "captcha", chat_id=-100555)
    asyncio.run(H.cb_welcome_toggle(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["captcha"] is False
    assert answers[0][1] is True and tg.calls == []


def test_inactive_guard_refuses(tg):
    store, bot = _Store(active=False), _Bot()
    cb, data, answers = _press("wset", "captcha")
    asyncio.run(H.cb_welcome_toggle(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["captcha"] is False and answers[0][1] is True


def test_toast_warns_when_the_needed_right_is_missing(tg):
    store, bot = _Store(), _Bot(can_restrict=False)
    cb, data, answers = _press("wset", "night_mode")
    asyncio.run(H.cb_welcome_toggle(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["night_mode"] is True
    assert "блокировка пользователей" in answers[0][0]


def test_all_settings_button_opens_the_guard_panel(tg):
    store, bot = _Store(), _Bot()
    cb, data, _ = _press("wpanel")
    asyncio.run(H.cb_welcome_panel(cb, data, bot, store))
    assert len(bot.sent) == 1
    chat_id, text, kw = bot.sent[0]
    assert chat_id == CHAT and "Модератор чатов — настройки" in text and kw["reply_markup"]


def test_recheck_rights_redraws_without_the_warning(tg):
    store, bot = _Store(), _Bot()
    cb, data, answers = _press("wrights")
    asyncio.run(H.cb_welcome_rights(cb, data, bot, store))
    assert answers == [("✅ Все права на месте", False)]
    assert "Не хватает прав" not in tg.calls[0][1]["rich_message"]["html"]


def test_callback_data_fits_telegram_limit():
    for key in list(H.gw.TOGGLES) + [""]:
        for action in ("wset", "wpanel", "wrights"):
            packed = H.GuardCb(action=action, chat_id=-1009999999999999, key=key).pack()
            assert len(packed.encode()) <= 64, packed
