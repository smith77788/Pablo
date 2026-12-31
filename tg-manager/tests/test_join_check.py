"""Проверка заявки в личке: бот пишет заявителю, «Я не бот» → одобрение.

Случай: в закрытом чате Infragram Society с капчей «Модератора чатов» заявки
не принимались сами — бот только присылал владельцу кнопки.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from services import join_check as jc

CHAT, USER = -1005880555013, 4242


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _Store:
    """guard_captcha_pending в памяти: (chat, user) -> запись."""

    def __init__(self):
        self.rows = {}

    async def add(self, pool, chat_id, user_id, msg_id, timeout, action="kick"):
        self.rows[(chat_id, user_id)] = {"chat_id": chat_id, "user_id": user_id,
                                         "captcha_msg_id": msg_id, "action": action, "timeout": timeout}

    async def get(self, pool, chat_id, user_id):
        r = self.rows.get((chat_id, user_id))
        return dict(r) if r else None

    async def resolve(self, pool, chat_id, user_id):
        return self.rows.pop((chat_id, user_id), None)


@pytest.fixture
def store(monkeypatch):
    s = _Store()
    monkeypatch.setattr(jc.cg, "captcha_add", s.add)
    monkeypatch.setattr(jc.cg, "captcha_get", s.get)
    monkeypatch.setattr(jc.cg, "captcha_resolve", s.resolve)
    return s


class _Bot:
    def __init__(self, dm_fails=False, approve_fails=False):
        self.sent, self.approved, self.declined, self.edited = [], [], [], []
        self.dm_fails, self.approve_fails = dm_fails, approve_fails

    async def send_message(self, chat_id, text, **kw):
        if self.dm_fails:
            raise RuntimeError("Forbidden: bot can't initiate conversation with a user")
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=77)

    async def approve_chat_join_request(self, chat_id, user_id):
        if self.approve_fails:
            raise RuntimeError("Bad Request: HIDE_REQUESTER_MISSING")
        self.approved.append((chat_id, user_id))

    async def decline_chat_join_request(self, chat_id, user_id):
        self.declined.append((chat_id, user_id))

    async def edit_message_text(self, text, *, chat_id, message_id):
        self.edited.append((chat_id, message_id, text))


CJR = {"chat": {"id": CHAT, "title": "Infragram Society"}, "from": {"id": USER}, "user_chat_id": USER}
ON = {"captcha": True, "captcha_timeout": 120}


def test_request_gets_dm_and_pending_check(store):
    bot = _Bot()
    assert _run(jc.start(None, bot, ON, CJR))
    assert bot.sent and bot.sent[0][0] == USER and "Infragram Society" in bot.sent[0][1]
    row = store.rows[(CHAT, USER)]
    assert row["action"] == jc.ACTION_JOIN and row["captcha_msg_id"] == 77
    assert row["timeout"] == jc.MIN_TIMEOUT, "в личку заглядывают не сразу — не меньше 5 минут"


def test_check_off_or_dm_closed_goes_to_owner(store):
    assert not _run(jc.start(None, _Bot(), {"captcha": False}, CJR))
    assert not _run(jc.start(None, _Bot(dm_fails=True), ON, CJR))
    assert not _run(jc.start(None, _Bot(), ON, {**CJR, "user_chat_id": None}))
    assert store.rows == {}


def test_button_approves_and_skips_chat_captcha(store):
    bot = _Bot()
    _run(jc.start(None, bot, ON, CJR))
    text = _run(jc.passed(None, bot, CHAT, USER))
    assert "одобрена" in text and bot.approved == [(CHAT, USER)]
    assert store.rows[(CHAT, USER)]["action"] == jc.ACTION_PASSED
    # Вошёл в чат — капча в чате не спрашивает второй раз, отметка снята.
    assert _run(jc.consume_passed(None, CHAT, USER))
    assert not _run(jc.consume_passed(None, CHAT, USER))


def test_button_without_pending_does_nothing(store):
    bot = _Bot()
    assert "не действует" in _run(jc.passed(None, bot, CHAT, USER))
    assert bot.approved == []
    # Обычная капча в чате (kick) не считается проверкой заявки.
    _run(store.add(None, CHAT, USER, 5, 120, "kick"))
    assert "не действует" in _run(jc.passed(None, bot, CHAT, USER))
    assert not _run(jc.consume_passed(None, CHAT, USER))


def test_approve_error_is_russian(store):
    bot = _Bot(approve_fails=True)
    _run(jc.start(None, bot, ON, CJR))
    assert "Заявки уже нет" in _run(jc.passed(None, bot, CHAT, USER))


def test_expired_check_declines_and_tells_user():
    bot = _Bot()
    _run(jc.expire(bot, {"chat_id": CHAT, "user_id": USER, "captcha_msg_id": 77, "action": jc.ACTION_JOIN}))
    assert bot.declined == [(CHAT, USER)]
    assert bot.edited and bot.edited[0][:2] == (USER, 77)
    bot2 = _Bot()
    _run(jc.expire(bot2, {"chat_id": CHAT, "user_id": USER, "captcha_msg_id": 0, "action": jc.ACTION_PASSED}))
    assert bot2.declined == [] and bot2.edited == []


def test_runner_does_not_kick_join_checks(monkeypatch):
    """Сметатель капчи: заявитель ещё не в чате — его не банят, заявку отклоняют."""
    from services import chat_guard_runner as runner

    rows = [{"chat_id": CHAT, "user_id": 1, "captcha_msg_id": 0, "action": jc.ACTION_JOIN},
            {"chat_id": CHAT, "user_id": 2, "captcha_msg_id": 0, "action": jc.ACTION_PASSED},
            {"chat_id": CHAT, "user_id": 3, "captcha_msg_id": 0, "action": "kick"}]

    async def pop(pool, limit=50):
        return rows

    punished, expired = [], []

    async def punish(pool, bot, row):
        punished.append(row["user_id"])

    async def exp(bot, row):
        expired.append(row["user_id"])

    monkeypatch.setattr(runner.cg, "captcha_pop_expired", pop)
    monkeypatch.setattr(runner, "_punish_expired", punish)
    monkeypatch.setattr(jc, "expire", exp)
    assert _run(runner.sweep_once(None, None)) == 3
    assert punished == [3] and expired == [1, 2]


def test_handler_order_fleet_then_check_then_owner(monkeypatch, store):
    from bot.handlers import join_requests as jr
    from services import bot_event_notify as ben
    from services import join_own_fleet

    notified = []

    async def owners(pool, chat_id):
        return [7]

    async def notify(pool, bot, owner_id, *, bot_id, cjr):
        notified.append(cjr["from"]["id"])

    async def guarded(pool, chat_id):
        return {"settings": ON}

    async def fleet(pool, owners, user_id, username=""):
        return 7 if user_id == 111 else None

    monkeypatch.setattr(ben, "owners_of_chat", owners)
    monkeypatch.setattr(ben, "notify_join_request", notify)
    monkeypatch.setattr(jr, "_cjr_dict", lambda e: e.data)
    monkeypatch.setattr(jc.cg, "is_guarded", guarded)
    monkeypatch.setattr(join_own_fleet, "own_fleet_owner", fleet)
    from services import lead_desk
    leads = []

    async def record_lead(pool, owner_id, ident, **kw):
        leads.append((owner_id, ident["id"], kw["kind"], kw["chat_id"]))
        return 1
    monkeypatch.setattr(lead_desk, "record_lead", record_lead)
    bot = _Bot()

    def ev(uid, dm=True):
        return SimpleNamespace(chat=SimpleNamespace(id=CHAT),
                               data={**CJR, "from": {"id": uid}, "user_chat_id": uid if dm else None})

    _run(jr.on_join_request(ev(111), bot, None))           # свой аккаунт флота
    _run(jr.on_join_request(ev(USER), bot, None))          # человек: проверка в личке
    _run(jr.on_join_request(ev(999, dm=False), bot, None))  # написать нельзя: владельцу
    assert bot.approved == [(CHAT, 111)]
    assert [s[0] for s in bot.sent] == [USER]
    assert notified == [999]
    # Заявитель, которого бот проверяет сам, остаётся во «Входящих» владельца;
    # свой аккаунт флота лидом не записывается.
    assert leads == [(7, USER, "join_request", CHAT)]


def test_open_chat_button_after_approval():
    class B:
        async def get_chat(self, chat_id):
            return SimpleNamespace(username=None, invite_link="https://t.me/+abc")
    m = _run(jc.open_chat_markup(B(), CHAT))
    assert m.inline_keyboard[0][0].url == "https://t.me/+abc"

    class Gone:
        async def get_chat(self, chat_id):
            raise RuntimeError("chat not found")
    assert _run(jc.open_chat_markup(Gone(), CHAT)) is None
