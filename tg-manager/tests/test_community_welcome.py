"""Приветствие сообщества: требования к новичку — отдельными полями и выделены.

Владелец: «требования к новому пользователю не заметны среди остального
текста». Раньше приветствие было одним полем и уходило сплошным текстом.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

from services import community_post_format as pf
from services import community_welcome as cw
from services import community_templates as ct

LEGACY = """👋 {name}, добро пожаловать в Infragram Society!

Это сообщество практиков Telegram-инфраструктуры.

С чего начать:
1. Прочитайте правила в 📌 Headquarters.
2. Представьтесь в 🤝 Networking.
3. Заполните профиль командой /me.

Команды: /find — найти специалиста, /help — все команды."""


def test_legacy_single_field_is_split_into_fields():
    w = cw.normalize({"enabled": True, "text": LEGACY, "ttl": 20})
    assert w["text"] == "👋 {username}, добро пожаловать в Infragram Society!\n\nЭто сообщество практиков Telegram-инфраструктуры."
    assert w["steps_title"] == "С чего начать"
    assert w["steps"] == ["Прочитайте правила в 📌 Headquarters.", "Представьтесь в 🤝 Networking.",
                          "Заполните профиль командой /me."]
    assert w["footer"].startswith("Команды: /find") and w["ttl"] == 20
    # Кнопки по умолчанию для старого приветствия — полный набор для новичка
    # (владелец 27.12.2026: «кнопок для нового пользователя мало»).
    assert [b["target"] for b in w["buttons"]] == [b["target"] for b in cw.DEFAULT_BUTTONS]
    # Повторная нормализация ничего не меняет (отпечаток плана стабилен).
    assert cw.normalize(w) == w


def test_text_without_steps_stays_intact():
    w = cw.normalize({"text": "Привет, {name}!\nРады видеть."})
    assert w["text"] == "Привет, {name}!\nРады видеть." and w["steps"] == [] and w["footer"] == ""


def test_requirements_are_highlighted_in_the_message():
    h = cw.render_html(cw.normalize({"text": LEGACY}))
    assert h.startswith("<b>👋 {username}, добро пожаловать в Infragram Society!</b>")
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
    assert src.count("await greet(") == 3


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


def _user(uid=7, username="", full_name="Анна <Б>"):
    return SimpleNamespace(id=uid, username=username, full_name=full_name, first_name=full_name)


def test_username_placeholder_makes_members_findable():
    """{username} — @ник: по нему новичка находят поиском в истории чата.
    Без ника — упоминание по id с именем, оно тоже ведёт в профиль."""
    tpl = "<b>👋 {username}, добро пожаловать в {chat}!</b> {name}"
    assert cw.fill(tpl, _user(username="anna_b"), "Society") == \
        "<b>👋 @anna_b, добро пожаловать в Society!</b> Анна &lt;Б&gt;"
    assert cw.fill(tpl, _user(), "") == \
        '<b>👋 <a href="tg://user?id=7">Анна &lt;Б&gt;</a>, добро пожаловать в чат!</b> Анна &lt;Б&gt;'


def test_template_greeting_switches_to_username_once():
    assert cw.normalize({"text": "👋 {name}, привет!", "steps": []})["text"] == "👋 {username}, привет!"
    # {name} в другом месте текста — выбор владельца, не трогаем.
    assert cw.normalize({"text": "Привет! Рады, {name}.", "steps": []})["text"] == "Привет! Рады, {name}."
    assert all("{name}" not in cw.normalize(t["config"]["welcome"] if "config" in t else t["welcome"])["text"]
               for t in (ct.builtin(x["key"]) for x in ct.builtin_templates()))


def test_chat_guard_fills_placeholders_in_one_place():
    src = open("bot/handlers/chat_guard.py", encoding="utf-8").read()
    assert '.replace("{name}"' not in src and "send_welcome" not in src


def test_topic_icon_falls_back_to_a_similar_telegram_icon():
    """Эмодзи раздела нет в наборе иконок Telegram — берём близкую по смыслу,
    а не оставляем цветной кружок. Только из того, что вернул Telegram."""
    import asyncio

    from services import community_builder as cb

    class Tg:
        async def call(self, method, **_p):
            assert method == "getForumTopicIconStickers"
            return [{"emoji": "📣", "custom_emoji_id": "111"}, {"emoji": "🔎", "custom_emoji_id": "222"}]

    async def go():
        icons = None
        got = []
        for e in ("📢", "🔍", "🛟", "📣"):
            icon, icons = await cb._topic_icon(Tg(), None, icons, e)
            got.append(icon)
        return got
    assert asyncio.run(go()) == ["111", "222", "", "111"]
    assert ct.topic_icon_candidates("⚙️")[0] == "⚙"


def test_ai_posts_get_links_to_deployed_sections_only():
    import asyncio

    from services import community_ai as cai

    class Pool:
        async def fetch(self, _sql, _cid):
            return [{"item_key": "topic:market", "tg_thread_id": 5}, {"item_key": "topic:bots", "tg_thread_id": 7}]

    com = {"id": 1, "tg_chat_id": -1001234, "chat_info": {"username": "society"},
           "config": {"sections": [{"key": "market", "emoji": "📊", "title": "Рынок", "purpose": "Цены и спрос"},
                                   {"key": "bots", "emoji": "🤖", "title": "Боты", "description": "Готовые боты"},
                                   {"key": "jobs", "emoji": "💼", "title": "Работа", "purpose": "Вакансии"}]}}
    links = asyncio.run(cai.section_links(Pool(), com, skip="bots"))
    # «Работа» ещё не создана в группе, «Боты» — текущий раздел поста.
    assert links == [("📊 Рынок", "Цены и спрос", "https://t.me/society/5")]
    assert asyncio.run(cai.section_links(Pool(), {**com, "tg_chat_id": None})) == []



def test_builder_group_greets_with_current_settings_not_the_old_copy():
    """Баг 25.12: после выкладки нового вида новички Society получали старое
    простое приветствие — «Охрана чатов» слала копию, сохранённую прошлым
    развёртыванием. Теперь для группы конструктора берутся текущие настройки."""
    import asyncio

    from services import community_builder as cb

    legacy = ("👋 {name}, добро пожаловать в Infragram Society!\n\nС чего начать:\n"
              "1. Прочитайте правила.\n2. Представьтесь.\n\nКоманды: /find, /help.")
    com = {"id": 3, "chat_info": {}, "config": {"welcome": {"enabled": True, "text": legacy}}}
    sent = {}

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            sent.update(chat_id=chat_id, text=text, **kw)
            return "msg"

    async def by_chat(_pool, chat_id):
        return com if chat_id == -100123 else None

    async def threads(_pool, _cid):
        return {"hq": 11, "networking": 12}

    old = {"welcome_text": "старый простой текст {name}", "welcome_buttons": []}
    mp = __import__("pytest").MonkeyPatch()
    mp.setattr(cb, "community_by_chat", by_chat)
    mp.setattr(cb, "section_threads", threads)
    try:
        assert asyncio.run(cw.greet(Bot(), -100123, _user(username="bino"), "Society", old, pool=object())) == "msg"
        assert sent["text"].startswith("<b>👋 @bino, добро пожаловать в Infragram Society!</b>")
        assert "<blockquote>1️⃣ Прочитайте правила." in sent["text"]
        # Разделы, которых в группе нет (маркетплейс, вакансии, база), не выходят;
        # кнопки-подсказки — выходят (27.12.2026: «кнопок для новичка мало»).
        assert [b.text for row in sent["reply_markup"].inline_keyboard for b in row] == [
            "📌 Правила", "🤝 Представиться", "👤 Мой профиль", "🔎 Найти специалиста", "❓ Все команды"]
        # Чат не из конструктора — как раньше, по настройкам «Охраны чатов».
        asyncio.run(cw.greet(Bot(), -5, _user(), "Чат", old, pool=object()))
        assert sent["text"] == "старый простой текст Анна &lt;Б&gt;"
        # Приветствие выключено в конструкторе — не шлём ничего.
        com["config"]["welcome"]["enabled"] = False
        sent.clear()
        assert asyncio.run(cw.greet(Bot(), -100123, _user(), "S", old, pool=object())) is None and not sent
    finally:
        mp.undo()


def test_zero_ttl_means_the_welcome_stays():
    """Баг 25.12: владелец поставил срок 0 («не удалять»), а приветствие всё
    равно исчезало — бот брал старый срок из копии прошлого развёртывания."""
    import asyncio

    from services import bg_tasks
    from services import community_builder as cb

    com = {"id": 3, "chat_info": {}, "config": {"welcome": {"enabled": True, "text": "Привет", "steps": [], "ttl": 0}}}
    spawned = []

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            return SimpleNamespace(message_id=55)

    async def by_chat(_pool, chat_id):
        return com if chat_id == -100123 else None

    async def threads(_pool, _cid):
        return {}

    mp = __import__("pytest").MonkeyPatch()
    mp.setattr(cb, "community_by_chat", by_chat)
    mp.setattr(cb, "section_threads", threads)
    mp.setattr(bg_tasks, "spawn", lambda coro: (spawned.append(coro), coro.close()))
    try:
        old = {"welcome_text": "x", "welcome_ttl": 60}
        asyncio.run(cw.greet(Bot(), -100123, _user(), "S", old, pool=object()))
        assert spawned == []
        com["config"]["welcome"]["ttl"] = 120
        asyncio.run(cw.greet(Bot(), -100123, _user(), "S", old, pool=object()))
        assert len(spawned) == 1
        # 0 в «Охране чатов» тоже значит «не удалять».
        asyncio.run(cw.greet(Bot(), -100123, _user(), "S", {**old, "welcome_ttl": 0}, pool=object()))
        asyncio.run(cw.greet(Bot(), -5, _user(), "S", {**old, "welcome_ttl": 0}, pool=object()))
        assert len(spawned) == 1
    finally:
        mp.undo()
