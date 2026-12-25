"""Приветствие сообщества: требования к новичку — отдельными полями и выделены.

Владелец: «требования к новому пользователю не заметны среди остального
текста». Раньше приветствие было одним полем и уходило сплошным текстом.
"""
from __future__ import annotations

import re

from services import community_post_format as pf
from services import community_welcome as cw

LEGACY = """👋 {name}, добро пожаловать в Infragram Society!

Это сообщество практиков Telegram-инфраструктуры.

С чего начать:
1. Прочитайте правила в 📌 Headquarters.
2. Представьтесь в 🤝 Networking.
3. Заполните профиль командой /me.

Команды: /find — найти специалиста, /help — все команды."""


def test_legacy_single_field_is_split_into_fields():
    w = cw.normalize({"enabled": True, "text": LEGACY, "ttl": 20})
    assert w["text"] == "👋 {name}, добро пожаловать в Infragram Society!\n\nЭто сообщество практиков Telegram-инфраструктуры."
    assert w["steps_title"] == "С чего начать"
    assert w["steps"] == ["Прочитайте правила в 📌 Headquarters.", "Представьтесь в 🤝 Networking.",
                          "Заполните профиль командой /me."]
    assert w["footer"].startswith("Команды: /find") and w["ttl"] == 20
    # Кнопки по умолчанию для старого приветствия: правила и знакомства.
    assert [b["target"] for b in w["buttons"]] == ["section:hq", "section:networking"]
    # Повторная нормализация ничего не меняет (отпечаток плана стабилен).
    assert cw.normalize(w) == w


def test_text_without_steps_stays_intact():
    w = cw.normalize({"text": "Привет, {name}!\nРады видеть."})
    assert w["text"] == "Привет, {name}!\nРады видеть." and w["steps"] == [] and w["footer"] == ""


def test_requirements_are_highlighted_in_the_message():
    h = cw.render_html(cw.normalize({"text": LEGACY}))
    assert h.startswith("<b>👋 {name}, добро пожаловать в Infragram Society!</b>")
    assert "<b>📋 С чего начать:</b>\n<blockquote>1️⃣ Прочитайте правила" in h
    assert "3️⃣ Заполните профиль командой /me.</blockquote>" in h
    assert h.rstrip().endswith("все команды.</i>")
    for t in set(re.findall(r"</?([a-z-]+)", h)):
        assert t in {"b", "i", "s", "a", "blockquote", "tg-spoiler"}, t
        assert len(re.findall(rf"<{t}[\s>]", h)) == h.count(f"</{t}>"), t


def test_owner_text_is_escaped_and_markup_works():
    h = cw.render_html({"text": "Привет <script>, {name}\n**важно**", "steps": ["Шаг <b>1</b>"]})
    assert "<script>" not in h and "&lt;script&gt;" in h and "<b>важно</b>" in h
    assert "Шаг &lt;b&gt;1&lt;/b&gt;" in h and "{name}" in h


def test_buttons_resolve_to_topics_and_skip_missing_sections():
    w = {"steps": [], "buttons": [{"text": "📌 Правила", "target": "section:hq"},
                                  {"text": "Сайт", "target": "https://example.com"},
                                  {"text": "Нет такого", "target": "section:ghost"},
                                  {"text": "Плохая", "target": "javascript:alert(1)"}]}
    out = cw.resolve_buttons(w, chat_id=-1001234567890, threads={"hq": 7})
    assert out == [{"text": "📌 Правила", "url": "https://t.me/c/1234567890/7"},
                   {"text": "Сайт", "url": "https://example.com"}]
    assert cw.keyboard(out) == {"inline_keyboard": [out]}
    assert cw.keyboard([{"text": "x", "url": "javascript:1"}]) is None


def test_templates_ship_structured_welcome():
    from services import community_templates as ct
    for t in ct.builtin_templates():
        w = ct.validate_config(t)["welcome"]
        assert w["steps"], t["key"]
        assert any(b["target"] == "section:hq" for b in w["buttons"]), t["key"]
    society = next(t for t in ct.builtin_templates() if t["key"] == "infragram_society")
    assert len(ct.validate_config(society)["welcome"]["steps"]) == 3


def test_chat_guard_sends_buttons_under_welcome():
    import asyncio
    sent = {}

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            sent.update(chat_id=chat_id, text=text, **kw)
            return "ok"

    settings = {"welcome_buttons": [{"text": "📌 Правила", "url": "https://t.me/c/1/7"},
                                    {"text": "🤝", "url": "https://t.me/c/1/9"},
                                    {"text": "3", "url": "https://t.me/c/1/11"}]}
    assert asyncio.run(cw.send_welcome(Bot(), -5, "<b>hi</b>", settings)) == "ok"
    assert sent["parse_mode"] == "HTML" and sent["chat_id"] == -5
    assert [[b.text for b in row] for row in sent["reply_markup"].inline_keyboard] == [["📌 Правила", "🤝"], ["3"]]
    asyncio.run(cw.send_welcome(Bot(), -5, "x", {}))
    assert sent["reply_markup"] is None
    # Обработчик «Охраны чатов» шлёт приветствие только через этот помощник.
    src = open("bot/handlers/chat_guard.py", encoding="utf-8").read()
    assert src.count("await send_welcome(") == 3


def test_builder_messages_get_bold_titles_and_labels():
    h = pf.builder_html("📌 Headquarters\n\nОписание <x>.\n\nНазначение: точка входа.\n\nПравила раздела:\n• одно")
    assert h == ("<b>📌 Headquarters</b>\n\nОписание &lt;x&gt;.\n\n<b>Назначение:</b> точка входа.\n\n"
                 "<b>Правила раздела:</b>\n• одно")
    nav = pf.builder_html("Навигация\n\n📌 HQ — правила\n💬 General — чат", nav=True)
    assert nav == "<b>Навигация</b>\n\n<b>📌 HQ</b> — правила\n<b>💬 General</b> — чат"


def test_builder_messages_are_sent_and_edited_as_html():
    import asyncio
    from services import community_builder as cb
    calls = []

    class TG:
        async def call(self, method, **kw):
            calls.append((method, kw))
            return {"message_id": 5} if method == "sendMessage" else True

    class Pool:
        async def execute(self, *a):
            return "UPDATE 1"

        async def fetchrow(self, *a):
            return {"id": 1}

    async def claim(*_a):
        return True

    async def noop(*_a, **_k):
        return None

    hooks = cb.Hooks(is_cancelled=noop, progress=noop, declare_total=noop, pause=noop)
    orig = (cb._claim, cb._record)
    cb._claim, cb._record = claim, noop
    try:
        asyncio.run(cb._apply_message(Pool(), TG(), cid=1, chat_id=-1, key="rules", h="h", text="Правила\n\nТекст <x>",
                                      thread_id=3, pin=False, row=None, op_id=1, hooks=hooks))
        asyncio.run(cb._apply_message(Pool(), TG(), cid=1, chat_id=-1, key="rules", h="h", text="Правила",
                                      thread_id=3, pin=False, row={"tg_message_id": 5}, op_id=1, hooks=hooks))
    finally:
        cb._claim, cb._record = orig
    (m1, p1), (m2, p2) = calls
    assert m1 == "sendMessage" and p1["parse_mode"] == "HTML" and p1["text"] == "<b>Правила</b>\n\nТекст &lt;x&gt;"
    assert m2 == "editMessageText" and p2["parse_mode"] == "HTML"
