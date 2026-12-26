"""Пульт «Модератора чатов» в личке: тонкие настройки, приветствие, стоп-слова,
ссылка-приглашение и предупреждения — без команд в группе.

Владелец (26.12.2026, второй круг): «Теперь улучши ещё раз всё максимально и
доработай». До этого порог и вид наказания, мьют, капча, часы ночного режима,
текст приветствия и стоп-слова менялись только командами в самой группе или
не менялись нигде, кроме мини-аппа.

Главное, что стережётся: смотреть пульт может только владелец чата, а менять —
владелец, который всё ещё админ этого чата; ввод в личке сохраняется в тот чат,
для которого его просили, и только пока эти условия держатся.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from services import chat_guard as cg
from services import guard_remote as gr

CHAT = -1001234567890
OWNER = 111
STRANGER = 222
BOT_ID = 42


# ── Чистая часть ─────────────────────────────────────────────────────────────

def test_cycles_go_round_and_unknown_value_starts_over():
    s = dict(cg.DEFAULT_SETTINGS)
    assert gr.next_values(s, "max_warns") == {"max_warns": 5}
    assert gr.next_values(dict(s, max_warns=5), "max_warns") == {"max_warns": 2}
    assert gr.next_values(dict(s, max_warns=4), "max_warns") == {"max_warns": 2}  # из мини-аппа
    assert gr.next_values(s, "night") == {"night_from": 22, "night_to": 6}
    assert gr.next_values(s, "antispam_forward") == {"antispam_forward": True}
    with pytest.raises(ValueError):
        gr.next_values(s, "owner_id")


def test_every_cycle_key_is_a_real_setting():
    for key in gr.CYCLES:
        keys = ("night_from", "night_to") if key == "night" else (key,)
        for k in keys:
            assert k in cg.DEFAULT_SETTINGS, k
        assert gr.label(cg.DEFAULT_SETTINGS, key)


def test_labels_say_what_is_set_now():
    s = dict(cg.DEFAULT_SETTINGS)
    assert gr.label(s, "max_warns") == "⚖️ Предупреждений до наказания: 3"
    assert gr.label(s, "warn_action") == "🔨 Наказание: мьют на 1 ч"
    assert gr.label(dict(s, warn_action="ban"), "warn_action") == "🔨 Наказание: бан"
    assert gr.label(s, "captcha_timeout") == "⏱ На капчу: 2 мин"
    assert gr.label(s, "night") == "🌙 Ночь: 23:00–07:00"
    assert gr.label(s, "night_tz") == "🕒 Часовой пояс ночи: UTC+3"
    assert gr.label(dict(s, welcome_ttl=0), "welcome_ttl") == "🗑 Приветствие не удаляется"
    assert gr.label(dict(s, newbie_minutes=1440), "newbie_minutes") == "🔒 Новички без медиа: 1 сутки"
    assert gr.toast(s, "max_warns") == "Предупреждений до наказания: 3"
    assert gr.toast(dict(s, antispam_forward=True), "antispam_forward") == "Без пересылок: включено ✅"


def test_stopwords_are_parsed_lowercase_without_repeats():
    assert gr.parse_stopwords("Казино, ставки\nбыстрый   заработок; казино") == [
        "казино", "ставки", "быстрый заработок"]
    with pytest.raises(ValueError):
        gr.parse_stopwords(" , ;\n")
    words, added = gr.merge_stopwords(["казино"], ["казино", "ставки"])
    assert words == ["казино", "ставки"] and added == 1
    full = [f"w{i}" for i in range(gr.STOPWORDS_LIMIT)]
    assert gr.merge_stopwords(full, ["новое"]) == (full, 0)


def test_welcome_text_is_checked():
    assert gr.clean_welcome("  Привет, {name}!  ") == "Привет, {name}!"
    with pytest.raises(ValueError):
        gr.clean_welcome("   ")
    with pytest.raises(ValueError):
        gr.clean_welcome("я" * (gr.WELCOME_MAX + 1))


def test_screens_texts():
    t = gr.welcome_screen_text("Мой чат", dict(cg.DEFAULT_SETTINGS, welcome_text="Привет!"))
    assert "«Мой чат»" in t and "Привет!" in t and "{name}" in t
    assert "выключено" in gr.welcome_screen_text("", cg.DEFAULT_SETTINGS)
    t = gr.stopwords_screen_text("Мой чат", dict(cg.DEFAULT_SETTINGS, stopwords=["казино"]))
    assert ": 1" in t and "казино" in t
    t = gr.warnings_screen_text("Мой чат", [{"user_id": 5, "warns": 2}], 12)
    assert "id 5 — 2" in t and "первые 1 из 12" in t
    assert "ни у кого" in gr.warnings_screen_text("Мой чат", [], 0)


# ── Хендлеры ─────────────────────────────────────────────────────────────────

pytest.importorskip("aiogram.exceptions")


class _Store:
    """guard_chats + guard_warnings в памяти, только запросы chat_guard."""

    def __init__(self, settings=None, *, owner=OWNER, active=True, warns=None):
        self.settings = json.dumps(settings or {})
        self.owner = owner
        self.active = active
        self.warns = dict(warns or {})

    async def fetchrow(self, q, *a):
        return {"id": 1, "owner_id": self.owner, "chat_id": a[0], "title": "Мой чат",
                "username": "", "is_active": self.active, "settings": self.settings}

    async def fetch(self, q, chat_id, limit, offset):
        rows = sorted(((u, w) for u, w in self.warns.items() if w > 0), key=lambda x: -x[1])
        return [{"user_id": u, "warns": w, "updated_at": None} for u, w in rows][offset:offset + limit]

    async def fetchval(self, q, *a):
        return sum(1 for w in self.warns.values() if w > 0)

    async def execute(self, q, *a):
        if "DELETE FROM guard_warnings" in q:
            self.warns.pop(a[1], None)
        elif "UPDATE guard_chats SET settings" in q:
            self.settings = a[1]


class _Bot:
    def __init__(self, *, admins=(OWNER,), link_fails=False):
        self.id = BOT_ID
        self._admins = set(admins)
        self._link_fails = link_fails
        self.links = []

    async def get_chat_member(self, chat_id, user_id):
        if user_id == BOT_ID:
            return NS(status="administrator", can_delete_messages=True, can_restrict_members=True)
        return NS(status="administrator" if user_id in self._admins else "member")

    async def get_me(self):
        return NS(username="guardbot")

    async def create_chat_invite_link(self, chat_id, **kw):
        if self._link_fails:
            raise RuntimeError("not enough rights")
        self.links.append((chat_id, kw))
        return NS(invite_link="https://t.me/+AbCdEf")


def _state():
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=OWNER,
                                                              user_id=OWNER))


def _press(R, action, key="", uid=OWNER):
    answers, edits, sent = [], [], []

    async def _answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    async def _edit(text, **kw):
        edits.append((text, kw))

    async def _send(text, **kw):
        sent.append((text, kw))

    cb = NS(from_user=NS(id=uid), answer=_answer,
            message=NS(chat=NS(id=uid, type="private"), edit_text=_edit, answer=_send))
    return cb, R.GuardCb(action=action, chat_id=CHAT, key=key), answers, edits, sent


def _msg(text, uid=OWNER):
    sent = []

    async def _answer(t, **kw):
        sent.append((t, kw))

    return NS(text=text, from_user=NS(id=uid), chat=NS(type="private"), answer=_answer), sent


def _datas(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


@pytest.fixture
def R():
    import bot.handlers.chat_guard_remote as mod
    return mod


def test_fine_settings_screen_has_a_button_per_setting(R):
    store = _Store()
    cb, data, answers, edits, _ = _press(R, "pfine")
    asyncio.run(R.cb_fine(cb, data, store))
    datas = _datas(edits[0][1]["reply_markup"])
    for key in gr.CYCLES:
        assert R.GuardCb(action="pcyc", chat_id=CHAT, key=key).pack() in datas, key
    assert all(len(d.encode()) <= 64 for d in datas)


def test_owner_cycles_a_setting(R):
    store, bot = _Store(), _Bot()
    cb, data, answers, edits, _ = _press(R, "pcyc", "max_warns")
    asyncio.run(R.cb_cycle(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["max_warns"] == 5
    assert answers == [("Предупреждений до наказания: 5", False)]
    labels = [b.text for row in edits[0][1]["reply_markup"].inline_keyboard for b in row]
    assert "⚖️ Предупреждений до наказания: 5" in labels


def test_night_cycle_writes_both_hours(R):
    store, bot = _Store(), _Bot()
    cb, data, *_ = _press(R, "pcyc", "night")
    asyncio.run(R.cb_cycle(cb, data, bot, store))
    s = cg.merge_settings(store.settings)
    assert (s["night_from"], s["night_to"]) == (22, 6)


def test_stranger_and_ex_admin_change_nothing(R):
    store = _Store()
    cb, data, answers, edits, _ = _press(R, "pcyc", "max_warns", uid=STRANGER)
    asyncio.run(R.cb_cycle(cb, data, _Bot(), store))
    assert answers[0][1] is True and edits == []
    cb, data, answers, edits, _ = _press(R, "pcyc", "max_warns")
    asyncio.run(R.cb_cycle(cb, data, _Bot(admins=()), store))
    assert answers[0][1] is True and edits == []
    assert cg.merge_settings(store.settings)["max_warns"] == 3


def test_welcome_is_written_from_private_chat(R):
    store, bot, state = _Store(), _Bot(), _state()
    cb, data, answers, edits, sent = _press(R, "pwedit")
    asyncio.run(R.cb_welcome_edit(cb, data, bot, store, state))
    assert asyncio.run(state.get_state()) == R.GuardRemoteFSM.welcome.state
    assert "Пришлите текст" in sent[0][0] and sent[0][1]["reply_markup"]   # с «Отменой»

    msg, out = _msg("я" * (gr.WELCOME_MAX + 5))
    asyncio.run(R.msg_welcome(msg, state, bot, store))
    assert "Слишком длинно" in out[0][0] and out[0][1]["reply_markup"]
    assert asyncio.run(state.get_state()) == R.GuardRemoteFSM.welcome.state   # можно поправить

    msg, out = _msg("Привет, {name}! Правила в закрепе.")
    asyncio.run(R.msg_welcome(msg, state, bot, store))
    assert cg.merge_settings(store.settings)["welcome_text"] == "Привет, {name}! Правила в закрепе."
    assert asyncio.run(state.get_state()) is None and "сохранено" in out[0][0]


def test_welcome_input_is_refused_if_owner_lost_admin_rights(R):
    store, state = _Store(), _state()
    asyncio.run(state.set_state(R.GuardRemoteFSM.welcome))
    asyncio.run(state.update_data(guard_chat_id=CHAT))
    msg, out = _msg("Привет!")
    asyncio.run(R.msg_welcome(msg, state, _Bot(admins=()), store))
    assert cg.merge_settings(store.settings)["welcome_text"] is None
    assert "Не получилось сохранить" in out[0][0] and asyncio.run(state.get_state()) is None


def test_welcome_off_keeps_the_text_for_later(R):
    store, bot = _Store({"welcome_text": "Свой текст"}), _Bot()
    cb, data, answers, edits, _ = _press(R, "pwoff")
    asyncio.run(R.cb_welcome_set(cb, data, bot, store))
    s = cg.merge_settings(store.settings)
    assert s["welcome_text"] is None and s["welcome_saved"] == "Свой текст"
    cb, data, answers, edits, _ = _press(R, "pwdef")
    asyncio.run(R.cb_welcome_set(cb, data, bot, store))
    from services import guard_welcome as gw
    assert cg.merge_settings(store.settings)["welcome_text"] == gw.DEFAULT_WELCOME


def test_stopwords_are_added_from_private_chat(R):
    store, bot, state = _Store({"stopwords": ["казино"]}), _Bot(), _state()
    cb, data, answers, edits, sent = _press(R, "pstadd")
    asyncio.run(R.cb_stopwords_add(cb, data, bot, store, state))
    msg, out = _msg("Казино, ставки, быстрый заработок")
    asyncio.run(R.msg_stopwords(msg, state, bot, store))
    assert cg.merge_settings(store.settings)["stopwords"] == ["казино", "ставки", "быстрый заработок"]
    assert out[0][0].startswith("✅ Добавлено: 2.")


def test_clearing_stopwords_asks_first(R):
    store, bot = _Store({"stopwords": ["казино", "ставки"]}), _Bot()
    cb, data, answers, edits, _ = _press(R, "pstclr")
    asyncio.run(R.cb_stopwords_clear_ask(cb, data, store))
    assert cg.merge_settings(store.settings)["stopwords"] == ["казино", "ставки"]
    assert "Удалить все стоп-слова (2)" in edits[0][0]
    cb, data, answers, edits, _ = _press(R, "pstclry")
    asyncio.run(R.cb_stopwords_clear(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["stopwords"] == []


def test_invite_link_is_created_and_sent(R):
    store, bot = _Store(), _Bot()
    cb, data, answers, edits, sent = _press(R, "plink")
    asyncio.run(R.cb_invite_link(cb, data, bot, store))
    assert bot.links == [(CHAT, {"name": "Infragram"})]
    assert "https://t.me/+AbCdEf" in sent[0][0]
    urls = [b.url for row in sent[0][1]["reply_markup"].inline_keyboard for b in row if b.url]
    assert urls and urls[0].startswith("https://t.me/share/url?url=")


def test_invite_link_without_rights_explains(R):
    store, bot = _Store(), _Bot(link_fails=True)
    cb, data, answers, edits, sent = _press(R, "plink")
    asyncio.run(R.cb_invite_link(cb, data, bot, store))
    assert sent == [] and answers[0][1] is True and "Пригласительные ссылки" in answers[0][0]


def test_warnings_are_listed_and_removed(R):
    store, bot = _Store(warns={501: 2, 502: 1}), _Bot()
    cb, data, answers, edits, _ = _press(R, "pwarn")
    asyncio.run(R.cb_warnings(cb, data, store))
    assert "id 501 — 2" in edits[0][0]
    assert R.GuardCb(action="pwrst", chat_id=CHAT, key="501").pack() in _datas(edits[0][1]["reply_markup"])
    cb, data, answers, edits, _ = _press(R, "pwrst", "501")
    asyncio.run(R.cb_warning_reset(cb, data, bot, store))
    assert 501 not in store.warns and answers[0][0] == "Предупреждения сняты"
    cb, data, answers, edits, _ = _press(R, "pwrst", "502", uid=STRANGER)
    asyncio.run(R.cb_warning_reset(cb, data, bot, store))
    assert 502 in store.warns


def test_remote_router_is_registered_before_general_text_handlers():
    import pathlib
    src = pathlib.Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    remote = src.index("chat_guard_remote_handler.router")
    assert remote < src.index("dp.include_router(start.router)")
