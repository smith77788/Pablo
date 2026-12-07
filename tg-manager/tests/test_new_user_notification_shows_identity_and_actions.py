"""Уведомление о новом пользователе показывает, КТО это, и даёт меню действий.

Было: «👤 Новый пользователь @ник запустил @бот» — ни Telegram ID, ни
телефона, ни одной кнопки. Человека без @username владелец не мог даже
найти, а завести в CRM, пригласить или написать — только руками в другом
экране. Теперь в тексте ID, @username (или «нет»), имя и телефон, ЕСЛИ он
есть на нашей стороне (иначе честное «нет данных»), а под уведомлением —
кнопки: CRM, пригласить, написать от бота, написать от менеджера, карточка.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from database import db
from services import bot_event_notify as ben
from services import bot_notify_routes as routes
from services import lead_desk as ld


USER = {"id": 5550001, "username": "ivan_p", "first_name": "Иван",
        "last_name": "<Петров>", "language_code": "ru", "is_premium": True}


# ── Текст ────────────────────────────────────────────────────────────────

def test_single_start_note_carries_id_username_and_phone():
    ev = ben.start_event(USER, USER["id"], new=True)
    ev["phone"] = "+79990001122"
    note = ben.start_note("shopbot", [ev])
    assert "<code>5550001</code>" in note
    assert "@ivan_p" in note
    assert "+79990001122" in note
    assert "Иван &lt;Петров&gt;" in note and "<Петров>" not in note
    assert "Premium" in note


def test_missing_phone_is_said_honestly_not_invented():
    ev = ben.start_event({"id": 42, "first_name": "Без ника"}, 42, new=True)
    note = ben.start_note("shopbot", [ev])
    assert "<code>42</code>" in note
    assert "Username: нет" in note
    assert "Телефон: нет данных" in note


def test_batch_lists_ids_next_to_names():
    batch = [ben.start_event({"id": 100 + i, "username": f"u{i}"}, 100 + i, new=True)
             for i in range(3)]
    note = ben.start_note("shopbot", batch)
    for i in range(3):
        assert f"@u{i} (<code>{100 + i}</code>)" in note


def test_join_request_and_member_join_show_identity_too():
    cjr = {"chat": {"id": -1001, "title": "Канал"}, "from": USER}
    one = ben.join_note(cjr["chat"], [ben.join_event(cjr)])
    assert "<code>5550001</code>" in one and "Телефон:" in one
    upd = {"chat": {"id": -1002, "title": "Чат"}, "date": 1700000000,
           "old_chat_member": {"status": "left", "user": USER},
           "new_chat_member": {"status": "member", "user": USER}}
    text = ben.member_join_note(upd["chat"], [ben.member_join_event(upd)])
    assert "<code>5550001</code>" in text and "@ivan_p" in text


# ── Кнопки ───────────────────────────────────────────────────────────────

def _buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def test_menu_has_all_quick_actions_and_fits_callback_limit():
    markup = ben.lead_buttons(2**40, bot_write=True, join=(7**12, -1001234567890, 2**40),
                              username="ivan_p", in_chat=True)
    texts = [b.text for b in _buttons(markup)]
    for label in ("Одобрить", "Отклонить", "В CRM", "Стадия", "В канал", "В другого бота",
                  "Написать от бота", "От менеджера", "Заметка", "Напомнить",
                  "Избранное", "Не писать", "Исключить", "Профиль", "Карточка",
                  "Аналитика"):
        assert any(label in t for t in texts), label
    for b in _buttons(markup):
        if b.url:
            assert b.url == "https://t.me/ivan_p"
            continue
        assert len(b.callback_data.encode()) <= 64, b.callback_data


def test_menu_rebuilt_from_lead_matches_its_source():
    """Возврат из подменю: заявка — с «Одобрить», вступивший — с «Исключить»."""
    req = {"id": 3, "tg_user_id": 9, "source_kind": "join_request", "source_bot_id": 4,
           "source_chat_id": -1001, "username": ""}
    texts = [b.text for b in _buttons(ben.menu_for(req))]
    assert "✅ Одобрить" in texts and not any("Профиль" in t for t in texts)
    joined = dict(req, source_kind="join", source_bot_id=0)
    texts = [b.text for b in _buttons(ben.menu_for(joined))]
    assert any("Исключить" in t for t in texts) and "✅ Одобрить" not in texts
    assert not any("от бота" in t for t in texts)


def test_approving_a_request_keeps_the_quick_actions():
    from bot.handlers.join_requests import _without_join_row
    markup = ben.lead_buttons(5, bot_write=True, join=(1, -1001, 9))
    left = [b for row in _without_join_row(markup).inline_keyboard for b in row]
    assert left and not any(b.callback_data.startswith("jreq:") for b in left)
    assert any(b.callback_data == "lead:crm:5:" for b in left)


def test_owner_invite_into_bot_is_a_new_user_event():
    ev = ben.start_event({"id": 77, "username": "guest"}, 77, new=True, invited=True)
    note = ben.start_note("otherbot", [ev])
    assert "Приглашён в бота" in note and "<code>77</code>" in note
    assert ld.botinvite_url("@otherbot") == "https://t.me/botinvite/otherbot"


def test_bot_button_only_where_the_bot_can_write():
    texts = [b.text for b in _buttons(ben.lead_buttons(1, bot_write=False))]
    assert not any("от бота" in t for t in texts)
    assert any("от менеджера" in t for t in texts)
    assert ld.bot_can_write({"source_bot_id": 5, "source_kind": "start"})
    assert ld.bot_can_write({"source_bot_id": 5, "source_kind": "join_request"})
    # Вступившему без /start бот первым не напишет; главный бот — не бот владельца.
    assert not ld.bot_can_write({"source_bot_id": 5, "source_kind": "join"})
    assert not ld.bot_can_write({"source_bot_id": 0, "source_kind": "start"})


# ── Доставка ─────────────────────────────────────────────────────────────

class _Pool:
    """Лид заводится (id=77), телефон находится в bot_users владельца."""

    def __init__(self):
        self.queries = []

    async def fetchval(self, q, *a):
        self.queries.append(q)
        return 77 if "INSERT INTO user_leads" in q else None

    async def fetchrow(self, q, *a):
        self.queries.append(q)
        if "FROM bot_users" in q:
            assert "mb.added_by = $1" in q  # телефон — только из ботов ЭТОГО владельца
            return {"phone": "+380501112233"}
        return None


def test_start_notification_goes_out_with_identity_and_menu(monkeypatch):
    sent = {}
    pending = []

    async def deliver_private(pool, bot, owner, kind, text, **kw):
        sent.update(text=text, **kw)
        return True

    monkeypatch.setattr(routes, "deliver", AsyncMock(return_value=False))
    monkeypatch.setattr(db, "notify_if_enabled", deliver_private)
    monkeypatch.setattr(ben, "submit", lambda key, event, send: pending.append((event, send)))
    pool = _Pool()

    async def run():
        await ben.notify_start(pool, object(), 9, bot_id=31, bot_name="shopbot",
                               event=ben.start_event(USER, USER["id"], new=True))
        event, send = pending.pop()
        await send([event])

    asyncio.run(run())
    assert "<code>5550001</code>" in sent["text"]
    assert "+380501112233" in sent["text"]
    data = [b.callback_data for b in _buttons(sent["reply_markup"])]
    assert "lead:crm:77:" in data and "lead:wb:77:" in data and "lead:wm:77:" in data


def test_notification_survives_a_dead_database(monkeypatch):
    """Лид не записался — уведомление всё равно уходит (просто без кнопок)."""
    sent = {}
    pending = []

    async def deliver_private(pool, bot, owner, kind, text, **kw):
        sent.update(text=text, **kw)
        return True

    monkeypatch.setattr(routes, "deliver", AsyncMock(return_value=False))
    monkeypatch.setattr(db, "notify_if_enabled", deliver_private)
    monkeypatch.setattr(ben, "submit", lambda key, event, send: pending.append((event, send)))

    async def run():
        await ben.notify_start(object(), object(), 9, bot_id=31, bot_name="shopbot",
                               event=ben.start_event(USER, USER["id"], new=True))
        event, send = pending.pop()
        await send([event])

    asyncio.run(run())
    assert "<code>5550001</code>" in sent["text"]
    assert "Телефон: нет данных" in sent["text"]
    assert sent["reply_markup"] is None


def test_stats_text_is_russian_and_counts_failures():
    text = ld.stats_text({"leads": {"total": 5, "starts": 3, "joins": 1, "requests": 1,
                                    "in_crm": 2},
                          "actions": [{"action": "message", "via": "bot", "ok": 2, "failed": 1}]})
    assert "Всего: 5" in text and "В CRM: 2" in text
    assert "Сообщение от бота: 2, не удалось: 1" in text


# ── Номер, который отдаёт сам Telegram ──────────────────────────────────

class _LivePool:
    """У нас номера нет; есть менеджер-аккаунт 5; лид 88 ещё не проверялся."""

    def __init__(self):
        self.saved = None

    async def fetchval(self, q, *a):
        if "INSERT INTO user_leads" in q:
            return 88
        if "count(*) FROM user_leads" in q:
            return 0
        return None

    async def fetchrow(self, q, *a):
        if "FROM virtual_managers" in q:
            return {"account_id": 5, "phone": "+1", "username": "mgr", "first_name": ""}
        return None

    async def fetch(self, q, *a):
        return []

    async def execute(self, q, *a):
        if "UPDATE user_leads SET tg_phone" in q:
            self.saved = a
        return "UPDATE 1"


def _live_run(monkeypatch, profile_result):
    from services import account_console

    calls = []

    async def acc(pool, acc_id, owner):
        return {"id": acc_id, "session_str": "s"}

    async def profile(session, acc, uid, **kw):
        calls.append((acc["id"], uid, kw.get("username")))
        return profile_result

    monkeypatch.setattr(db, "get_account_for_telethon", acc)
    monkeypatch.setattr(account_console, "get_user_profile", profile)
    sent = {}
    pending = []

    async def deliver_private(pool, bot, owner, kind, text, **kw):
        sent.update(text=text, **kw)
        return True

    monkeypatch.setattr(routes, "deliver", AsyncMock(return_value=False))
    monkeypatch.setattr(db, "notify_if_enabled", deliver_private)
    monkeypatch.setattr(ben, "submit", lambda key, event, send: pending.append((event, send)))
    pool = _LivePool()

    async def run():
        await ben.notify_start(pool, object(), 9, bot_id=31, bot_name="shopbot",
                               event=ben.start_event(USER, USER["id"], new=True))
        event, send = pending.pop()
        await send([event])

    asyncio.run(run())
    return sent, calls, pool


def test_phone_open_in_privacy_is_read_from_telegram(monkeypatch):
    sent, calls, pool = _live_run(
        monkeypatch, {"ok": True, "profile": {"phone": "380671234567"}})
    assert calls == [(5, 5550001, "ivan_p")]  # менеджер, по нику
    assert "<code>+380671234567</code>" in sent["text"]
    assert pool.saved[2:] == ("+380671234567", "found")  # закэшировано на лиде


def test_phone_hidden_by_privacy_is_said_so(monkeypatch):
    sent, _calls, pool = _live_run(monkeypatch, {"ok": True, "profile": {"phone": None}})
    assert "скрыт настройками приватности" in sent["text"]
    assert pool.saved[3] == "hidden"


def test_live_check_respects_hourly_ceiling():
    class _Busy(_LivePool):
        async def fetchval(self, q, *a):
            if "count(*) FROM user_leads" in q:
                return ld.LIVE_PER_HOUR
            return await super().fetchval(q, *a)

    res = asyncio.run(ld.live_phone(_Busy(), 9, 88, {"id": 1, "username": "x"}))
    assert res == (None, None)
