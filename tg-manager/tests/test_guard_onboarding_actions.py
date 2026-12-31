"""Подключение бота к группе и каналу: что видит человек и что можно сделать сразу.

Владелец (26.12.2026): «Убедись что всё сделано грамотно, четко, удобно и
максимально много полезных быстрых действий, возможностей и функций» — про то,
что бот присылает, когда его делают админом чата или канала.

НАХОДКИ, КОТОРЫЕ ЗДЕСЬ СТЕРЕГУТСЯ.
  • Ссылка «выдать права» просила право `ban_users`, которого у Telegram нет
    (бан входит в restrict_members), и не просила invite_users — без него заявки
    на вступление владельцу не приходят.
  • Анонимный админ группы приходит как @GroupAnonymousBot — чат записывался
    на этот служебный id, и владелец его никогда не видел.
  • Добавили бота участником — просьба «выдайте права» была без кнопки.
  • Заметка «не хватает прав» — без кнопок, хотя у поста они есть.
  • Пульт чата в личке только показывал «вкл/выкл» и отправлял в /guard в чате.
  • Канал без права публиковать: личка обещала заявки (нужен invite_users) и не
    говорила, что публиковать бот не может.
Новое: пресеты «Строгая защита» / «Мягкая», личка владельцу после активации с
пультом, пульт в личке с тумблерами, быстрые действия у канала.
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
from services import guard_welcome as gw  # noqa: E402

CHAT = -1001234567890
OWNER = 111
STRANGER = 222
BOT_ID = 42

# core.telegram.org/api/links — права, которые понимает ?startgroup=…&admin=…
TELEGRAM_ADMIN_RIGHTS = {
    "change_info", "post_messages", "edit_messages", "delete_messages", "restrict_members",
    "invite_users", "pin_messages", "manage_topics", "promote_members", "manage_video_chats",
    "anonymous", "manage_chat", "post_stories", "edit_stories", "delete_stories",
    "manage_direct_messages", "manage_tags",
}


class _Tg:
    def __init__(self):
        self.calls = []

    async def call(self, method, **params):
        self.calls.append((method, params))
        return {"message_id": 77}


@pytest.fixture
def tg(monkeypatch):
    fake = _Tg()

    @contextlib.asynccontextmanager
    async def _fake(bot):
        yield fake

    monkeypatch.setattr(H, "_main_bot_tg", _fake)
    return fake


class _Bot:
    def __init__(self, *, can_restrict=True, admins=(OWNER,)):
        self.id = BOT_ID
        self.token = "test-token"
        self.sent = []
        self._can_restrict = can_restrict
        self._admins = set(admins)

    async def get_chat_member(self, chat_id, user_id):
        if user_id == BOT_ID:
            return NS(status="administrator", can_delete_messages=True,
                      can_restrict_members=self._can_restrict)
        return NS(status="administrator" if user_id in self._admins else "member")

    async def get_me(self):
        return NS(username="guardbot")

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        return NS(message_id=900)


class _Store:
    """guard_chats одной строкой + platform_users в памяти."""

    def __init__(self, settings=None, *, owner=OWNER, active=True, platform=(OWNER,)):
        self.settings = json.dumps(settings or {})
        self.owner = owner
        self.active = active
        self.platform = set(platform)
        self.registered = []

    async def fetchrow(self, q, *a):
        if "INSERT INTO guard_chats" in q:
            self.registered.append(a[0])
            self.active = True
        return {"id": 1, "owner_id": self.owner, "chat_id": CHAT, "title": "Мой чат",
                "username": "", "is_active": self.active, "settings": self.settings}

    async def fetchval(self, q, *a):
        if "platform_users" in q:
            return 1 if a[0] in self.platform else None
        return None

    async def execute(self, q, chat_id, settings_json=None):
        if settings_json is not None:
            self.settings = settings_json


def _buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def _event(old_status, new_status="administrator", *, promoter=OWNER, chat_type="supergroup",
           **rights):
    new = NS(status=new_status, can_delete_messages=True, can_restrict_members=True, **rights)
    old = NS(status=old_status, can_delete_messages=True, can_restrict_members=True)
    return NS(chat=NS(id=CHAT, type=chat_type, title="Мой чат", username="mych"),
              from_user=NS(id=promoter, is_bot=promoter == cg.ANON_ADMIN_ID),
              new_chat_member=new, old_chat_member=old)


# ── Права в ссылке ───────────────────────────────────────────────────────────

def test_requested_rights_are_all_known_to_telegram():
    rights = set(G._WANT_RIGHTS.split("+"))
    assert rights <= TELEGRAM_ADMIN_RIGHTS, rights - TELEGRAM_ADMIN_RIGHTS
    # бан — это restrict_members; заявки на вступление — invite_users.
    assert {"delete_messages", "restrict_members", "invite_users"} <= rights


# ── Владелец чата ────────────────────────────────────────────────────────────

def test_owner_of_skips_the_anonymous_admin_and_bots():
    assert cg.owner_of(NS(id=OWNER, is_bot=False)) == OWNER
    assert cg.owner_of(NS(id=cg.ANON_ADMIN_ID, is_bot=True)) == 0
    assert cg.owner_of(NS(id=cg.ANON_ADMIN_ID)) == 0
    assert cg.owner_of(None) == 0
    assert cg.owner_of(NS(id=-1001, is_bot=False)) == 0


def test_register_chat_fills_a_missing_owner_but_never_takes_one_away():
    """Текст запроса: владелец меняется, только если его не было."""
    import inspect
    src = inspect.getsource(cg.register_chat)
    assert "guard_chats.owner_id IN (0, $6)" in src and "EXCLUDED.owner_id > 0" in src
    assert "ANON_ADMIN_ID" in src


def test_anonymous_admin_activation_is_not_written_to_the_service_bot(tg):
    store, bot = _Store(), _Bot()
    asyncio.run(G.on_my_status(_event("left", promoter=cg.ANON_ADMIN_ID), bot, store))
    assert store.registered == [0]
    assert [m for m, _ in tg.calls] == ["sendRichMessage"]   # пост в чат всё равно есть
    assert bot.sent == []                                     # писать в личку некому


# ── Пост активации: пресеты ──────────────────────────────────────────────────

def _pack(action, key):
    return f"guard:{action}:{CHAT}:{key}"


def test_post_offers_presets_and_marks_the_current_one():
    s = dict(cg.DEFAULT_SETTINGS)
    post = gw.build_post("Мой чат", s, [], pack=_pack)
    first = post.actions[0]
    assert [a.data for a in first] == [_pack("wpre", "strict"), _pack("wpre", "soft")]
    assert first[1].text == "✅ Мягкая" and first[0].text == "🛡 Строгая защита"
    assert gw.preset_of(s) == "soft"


def test_strict_preset_turns_everything_on_and_keeps_owner_settings():
    s = dict(cg.DEFAULT_SETTINGS, stopwords=["казино"], welcome_text="Привет", max_warns=5)

    class _P:
        def __init__(self):
            self.settings = json.dumps(s)

        async def fetchrow(self, q, *a):
            return {"id": 1, "owner_id": OWNER, "chat_id": a[0], "title": "", "username": "",
                    "is_active": True, "settings": self.settings}

        async def execute(self, q, chat_id, settings_json):
            self.settings = settings_json

    pool = _P()
    out = asyncio.run(gw.apply_preset(pool, CHAT, "strict"))
    for key in ("captcha", "antiflood", "antispam_links", "antispam_forward", "newbie_restrict"):
        assert out[key] is True, key
    assert out["stopwords"] == ["казино"] and out["welcome_text"] == "Привет"
    assert out["max_warns"] == 5 and out["night_mode"] is False
    assert gw.preset_of(out) == "strict"
    back = asyncio.run(gw.apply_preset(pool, CHAT, "soft"))
    assert gw.preset_of(back) == "soft" and back["stopwords"] == ["казино"]
    with pytest.raises(ValueError):
        asyncio.run(gw.apply_preset(pool, CHAT, "nope"))


def test_strict_toast_warns_about_the_missing_right():
    assert "блокировка пользователей" in gw.preset_toast("strict", ["блокировка пользователей"])
    assert "блокировка" not in gw.preset_toast("strict", [])


def test_admin_presses_preset_in_the_post(tg):
    store, bot = _Store(), _Bot()
    answers = []

    async def _answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    cb = NS(from_user=NS(id=OWNER), answer=_answer,
            message=NS(chat=NS(id=CHAT, title="Мой чат"), message_id=55, text=None))
    asyncio.run(H.cb_welcome_preset(cb, H.GuardCb(action="wpre", chat_id=CHAT, key="strict"),
                                    bot, store))
    assert cg.merge_settings(store.settings)["captcha"] is True
    assert "Строгая защита" in answers[0][0]
    assert tg.calls[0][0] == "editMessageText"
    assert "✅ Строгая защита" in tg.calls[0][1]["rich_message"]["html"]


def test_stranger_cannot_press_a_preset(tg):
    store, bot = _Store(), _Bot()
    answers = []

    async def _answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    cb = NS(from_user=NS(id=STRANGER), answer=_answer,
            message=NS(chat=NS(id=CHAT, title="Мой чат"), message_id=55, text=None))
    asyncio.run(H.cb_welcome_preset(cb, H.GuardCb(action="wpre", chat_id=CHAT, key="strict"),
                                    bot, store))
    assert cg.merge_settings(store.settings)["captcha"] is False
    assert answers[0][1] is True and tg.calls == []


# ── Личка владельцу после активации ──────────────────────────────────────────

def test_owner_gets_a_private_remote_after_activation(tg):
    store, bot = _Store(), _Bot()
    asyncio.run(G.on_my_status(_event("left"), bot, store))
    assert [m for m, _ in tg.calls] == ["sendRichMessage"]
    assert len(bot.sent) == 1
    chat_id, text, kw = bot.sent[0]
    assert chat_id == OWNER and "«Мой чат»" in text and kw["parse_mode"] is None
    datas = {b.callback_data for b in _buttons(kw["reply_markup"]) if b.callback_data}
    assert H.GuardCb(action="view", chat_id=CHAT).pack() in datas
    assert H.GuardCb(action="ppre", chat_id=CHAT, key="strict").pack() in datas
    assert H.GuardCb(action="menu").pack() in datas


def test_no_private_message_to_an_account_that_never_started_the_bot(tg):
    """Массовый инвайт повышает бота аккаунтами — им в личку не пишем."""
    store, bot = _Store(platform=()), _Bot()
    asyncio.run(G.on_my_status(_event("left"), bot, store))
    assert [m for m, _ in tg.calls] == ["sendRichMessage"] and bot.sent == []


def test_owner_note_mentions_missing_rights_and_offers_the_fix(tg):
    store, bot = _Store(), _Bot()
    ev = _event("left")
    ev.new_chat_member.can_restrict_members = False
    asyncio.run(G.on_my_status(ev, bot, store))
    _, text, kw = bot.sent[0]
    assert "блокировка пользователей" in text
    urls = [b.url for b in _buttons(kw["reply_markup"]) if b.url]
    assert urls and "startgroup=guard" in urls[0] and "ban_users" not in urls[0]


# ── Добавили участником ──────────────────────────────────────────────────────

def test_added_as_member_gets_a_one_tap_rights_button():
    store, bot = _Store(), _Bot()
    asyncio.run(G.on_my_status(_event("left", "member"), bot, store))
    assert len(bot.sent) == 1
    chat_id, text, kw = bot.sent[0]
    assert chat_id == CHAT and "администратором" in text
    url = _buttons(kw["reply_markup"])[0].url
    assert url.startswith("https://t.me/guardbot?startgroup=guard&admin=")


# ── Заметка о правах ─────────────────────────────────────────────────────────

def test_rights_note_has_buttons_and_recheck_updates_it(tg):
    store, bot = _Store(), _Bot(can_restrict=False)
    ev = _event("administrator")
    ev.new_chat_member.can_restrict_members = False
    asyncio.run(G.on_my_status(ev, bot, store))
    _, text, kw = bot.sent[0]
    assert "Не хватает прав" in text
    datas = [b.callback_data for b in _buttons(kw["reply_markup"]) if b.callback_data]
    assert H.GuardCb(action="nrights", chat_id=CHAT).pack() in datas

    edits, answers = [], []

    async def _edit(text, **kw):
        edits.append((text, kw))

    async def _answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    bot._can_restrict = True
    cb = NS(from_user=NS(id=OWNER), answer=_answer,
            message=NS(chat=NS(id=CHAT), message_id=901, edit_text=_edit))
    asyncio.run(H.cb_note_rights(cb, H.GuardCb(action="nrights", chat_id=CHAT), bot))
    assert answers == [("✅ Все права на месте", False)]
    assert edits and "Права на месте" in edits[0][0] and edits[0][1]["reply_markup"] is None

    cb.from_user = NS(id=STRANGER)
    answers.clear()
    asyncio.run(H.cb_note_rights(cb, H.GuardCb(action="nrights", chat_id=CHAT), bot))
    assert answers[0][1] is True and len(edits) == 1


# ── Пульт чата в личке ───────────────────────────────────────────────────────

def _private_press(action, key="", uid=OWNER):
    answers, edits = [], []

    async def _answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    async def _edit(text, **kw):
        edits.append((text, kw))

    cb = NS(from_user=NS(id=uid), answer=_answer,
            message=NS(chat=NS(id=uid, type="private"), message_id=5, edit_text=_edit))
    return cb, H.GuardCb(action=action, chat_id=CHAT, key=key), answers, edits


def test_private_remote_shows_every_toggle_and_preset():
    store, bot = _Store(), _Bot()
    cb, data, answers, edits = _private_press("view")
    asyncio.run(H.cb_private_view(cb, data, bot, store))
    text, kw = edits[0]
    assert "«Мой чат»" in text and "работает" in text and kw["parse_mode"] is None
    datas = {b.callback_data for b in _buttons(kw["reply_markup"]) if b.callback_data}
    for key in gw.TOGGLES:
        assert H.GuardCb(action="pset", chat_id=CHAT, key=key).pack() in datas, key
    for key in gw.PRESETS:
        assert H.GuardCb(action="ppre", chat_id=CHAT, key=key).pack() in datas, key
    for action in ("pfine", "pwel", "pstop", "pwarn", "plink"):
        assert H.GuardCb(action=action, chat_id=CHAT).pack() in datas, action
    assert H.GuardCb(action="menu").pack() in datas
    assert all(len(d.encode()) <= 64 for d in datas)


def test_private_remote_is_not_shown_to_someone_else():
    store, bot = _Store(), _Bot()
    cb, data, answers, edits = _private_press("view", uid=STRANGER)
    asyncio.run(H.cb_private_view(cb, data, bot, store))
    assert edits == [] and answers[0][1] is True


def test_owner_toggles_from_private_chat():
    store, bot = _Store(), _Bot()
    cb, data, answers, edits = _private_press("pset", "antiflood")
    asyncio.run(H.cb_private_change(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["antiflood"] is True
    assert answers == [("Антифлуд: включено ✅", False)]
    labels = [b.text for b in _buttons(edits[0][1]["reply_markup"])]
    assert "✅ Антифлуд" in labels


def test_owner_applies_strict_preset_from_private_chat():
    store, bot = _Store(), _Bot()
    cb, data, answers, edits = _private_press("ppre", "strict")
    asyncio.run(H.cb_private_change(cb, data, bot, store))
    s = cg.merge_settings(store.settings)
    assert s["captcha"] and s["antiflood"] and s["antispam_links"]
    assert "строгая" in edits[0][0]


def test_owner_removed_from_chat_admins_cannot_change_from_private():
    store, bot = _Store(), _Bot(admins=())
    cb, data, answers, edits = _private_press("pset", "captcha")
    asyncio.run(H.cb_private_change(cb, data, bot, store))
    assert cg.merge_settings(store.settings)["captcha"] is False
    assert answers[0][1] is True and edits == []


def test_private_list_opens_the_remote_not_the_old_readonly_card():
    """Обработчик «view» один — пульт; старая карточка с «используйте /guard» убрана."""
    import inspect
    assert not hasattr(G, "cb_view")
    assert "Менять настройки удобнее" not in inspect.getsource(G)


# ── Канал ────────────────────────────────────────────────────────────────────

def test_channel_without_post_right_explains_and_offers_the_right():
    store, bot = _Store(), _Bot()
    ev = _event("left", chat_type="channel", can_post_messages=False, can_invite_users=False)
    asyncio.run(G.on_my_status(ev, bot, store))
    assert len(bot.sent) == 1
    chat_id, text, kw = bot.sent[0]
    assert chat_id == OWNER and "без права публиковать" in text
    assert "Пригласительные ссылки" in text          # заявки не обещаем без invite_users
    assert "теперь приходят" not in text
    url = _buttons(kw["reply_markup"])[0].url
    assert url == "https://t.me/guardbot?startchannel=va&admin=post_messages"


def test_channel_rights_edit_without_change_is_silent():
    store, bot = _Store(), _Bot()
    ev = _event("administrator", chat_type="channel", can_post_messages=False,
                can_invite_users=True)
    ev.old_chat_member.can_invite_users = True
    ev.old_chat_member.can_post_messages = False
    asyncio.run(G.on_my_status(ev, bot, store))
    assert bot.sent == []


def test_channel_note_texts():
    t = gw.channel_note("Новости", can_post=True, can_invite=True)
    assert "«Новости»" in t and "Без вашей команды ничего не публикую" in t
    assert "Заявки на вступление в канал теперь приходят вам" in t
    t = gw.channel_note("", can_post=True, can_invite=False)
    assert "ваш канал" in t and "Пригласительные ссылки" in t


def test_channel_quick_actions():
    kb = H.channel_actions(NS(id=-1001234567890, username="news"), 1234567890)
    datas = [b.callback_data for b in _buttons(kb)]
    assert H.CheckupCb(action="lead", id=1234567890).pack() in datas
    assert H.CheckupCb(action="scan", id=1234567890).pack() in datas
    assert "nroute:here:-1001234567890" in datas
    assert all(len(d.encode()) <= 64 for d in datas)
    # Закрытый канал разобрать по публичной странице нельзя — кнопки нет.
    kb = H.channel_actions(NS(id=-1001234567890, username=None), 1234567890)
    assert H.CheckupCb(action="scan", id=1234567890).pack() not in [
        b.callback_data for b in _buttons(kb)]


def test_scan_button_runs_the_same_checkup_for_the_owners_channel(monkeypatch):
    import bot.handlers.channel_checkup as C
    from services import channel_admin as ca

    rows = {1: {"channel_id": 1, "title": "Новости", "username": "news"},
            2: {"channel_id": 2, "title": "Закрытый", "username": ""}}

    async def _row(pool, uid, cid):
        return rows.get(cid) if uid == OWNER else None

    ran = []

    async def _run(message, uid, raw, pool):
        ran.append((uid, raw))

    monkeypatch.setattr(ca, "channel_row", _row)
    monkeypatch.setattr(C, "_run", _run)
    answers = []

    async def _answer(text=None, show_alert=False):
        answers.append((text, show_alert))

    cb = NS(from_user=NS(id=OWNER), answer=_answer, message=NS())
    asyncio.run(C.cb_scan(cb, C.CheckupCb(action="scan", id=1), None))
    assert ran == [(OWNER, "@news")]
    asyncio.run(C.cb_scan(cb, C.CheckupCb(action="scan", id=2), None))
    assert len(ran) == 1 and answers[-1][1] is True
    cb.from_user = NS(id=STRANGER)
    asyncio.run(C.cb_scan(cb, C.CheckupCb(action="scan", id=1), None))
    assert len(ran) == 1


def test_notify_here_skips_the_forward_step(monkeypatch):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    import bot.handlers.notify_channel_setup as N

    checked = []

    async def _verify(bot, ref, owner_id):
        checked.append((ref, owner_id))
        return int(ref), "Новости"

    monkeypatch.setattr(N, "verify_destination", _verify)

    class _Pool:
        async def fetch(self, q, *a):
            return []

    sent = []

    async def _answer_msg(text, **kw):
        sent.append((text, kw))

    async def _answer(*a, **kw):
        return None

    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=OWNER,
                                                               user_id=OWNER))
    cb = NS(from_user=NS(id=OWNER), data=f"nroute:here:{CHAT}", answer=_answer, bot=NS(),
            message=NS(chat=NS(type="private"), answer=_answer_msg))
    asyncio.run(N.cb_notify_setup(cb, _Pool(), state))
    assert checked == [(CHAT, OWNER)]               # права проверены сейчас, не на слово
    assert asyncio.run(state.get_state()) == N.NotifyChannelSetup.scope.state
    assert asyncio.run(state.get_data())["notify_chat_id"] == CHAT
    assert "Новости" in sent[0][0] and sent[0][1]["reply_markup"]


# ── Группа → супергруппа ─────────────────────────────────────────────────────

def test_migration_moves_the_guard_to_the_new_chat_id(monkeypatch):
    from aiogram.dispatcher.event.bases import SkipHandler

    moved = []

    async def _migrate(pool, old, new):
        moved.append((old, new))
        return True

    monkeypatch.setattr(cg, "migrate_chat", _migrate)
    msg = NS(chat=NS(id=-555), migrate_to_chat_id=-100555)
    with pytest.raises(SkipHandler):
        asyncio.run(G.on_migrated(msg, None))
    assert moved == [(-555, -100555)]
