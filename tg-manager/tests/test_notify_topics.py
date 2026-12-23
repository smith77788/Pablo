"""Темы уведомлений: каждое уведомление — в свою вкладку, у проекта своя ветка.

Владелец попросил (23.12.2026): торговля и лиды — в одной вкладке, операции —
в другой, сбои — в третьей, статистика — в четвёртой, а у каждого магазина или
проекта своя ветка. Тесты держат главное:
  • темы выключены — ровно прежняя отправка в личку;
  • вид уведомления решает тему, тема создаётся один раз и запоминается;
  • проект уводит уведомление в свою ветку с пометкой вида;
  • удалённая тема создаётся заново, недоступная группа — запасной путь в личку;
  • сбой сети и блокировка бота не глотаются: у вызывающего свои повторы.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from services import notify_topics as T

OWNER = 7001
GROUP = -100777


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _Pool:
    """Отвечает на запросы notify_topics по смыслу, а не по точному тексту."""

    def __init__(self, mode="off", group=None, per_project=True, account_project=None,
                 op=None, op_accounts=None, network=None):
        self.settings = None if mode is None else {
            "mode": mode, "group_chat_id": group, "per_project": per_project}
        self.threads: dict[tuple[int, int, str], int] = {}
        self.errors: list = []
        self.account_project = account_project
        self.op = op
        self.op_accounts = op_accounts or []
        self.network = network

    async def fetchrow(self, q, *a):
        if "FROM notification_topic_settings" in q:
            return self.settings
        if "FROM operation_queue" in q:
            return self.op
        if "FROM network_nodes" in q:
            return self.network
        raise AssertionError(q)

    async def fetchval(self, q, *a):
        if q.startswith("SELECT thread_id FROM notification_topic_threads"):
            return self.threads.get((a[0], a[1], a[2]))
        if q.startswith("INSERT INTO notification_topic_threads"):
            key = (a[0], a[1], a[2])
            if key in self.threads:
                return None
            self.threads[key] = a[3]
            return a[3]
        if "FROM tg_accounts" in q:
            return self.account_project
        if "FROM network_instances" in q:
            return self.network and self.network["name"]
        raise AssertionError(q)

    async def fetch(self, q, *a):
        if "FROM tg_accounts" in q:
            return [{"project": p} for p in self.op_accounts]
        raise AssertionError(q)

    async def execute(self, q, *a):
        if q.startswith("DELETE FROM notification_topic_threads"):
            if self.threads.get((a[0], a[1], a[2])) == a[3]:
                del self.threads[(a[0], a[1], a[2])]
            return "DELETE 1"
        if q.startswith("UPDATE notification_topic_settings"):
            self.errors.append(a[1])
            return "UPDATE 1"
        raise AssertionError(q)


class _Bot:
    def __init__(self, fail_send=None, fail_create=None):
        self.created: list[tuple] = []
        self.sent: list[tuple] = []
        self.fail_send = list(fail_send or [])
        self.fail_create = fail_create
        self._next = 100

    async def create_forum_topic(self, chat_id, name, icon_color=None):
        if self.fail_create:
            raise self.fail_create
        self._next += 1
        self.created.append((chat_id, name, icon_color))
        return SimpleNamespace(message_thread_id=self._next)

    async def send_message(self, chat_id, text, **kw):
        if self.fail_send:
            exc = self.fail_send.pop(0)
            if exc is not None:
                raise exc
        self.sent.append((chat_id, text, kw))
        return SimpleNamespace(message_id=len(self.sent))


@pytest.fixture(autouse=True)
def _fresh():
    T.invalidate()
    yield
    T.invalidate()


def test_every_notification_kind_has_a_topic():
    from database import db

    for pref in db.NOTIFY_PREFS + ("lead_reply", "lead_reminder", "op_started", "digest", "mp_shop"):
        assert T.category_for(pref) in T.CATEGORIES, pref
    assert T.category_for("leads") == "sales"
    assert T.category_for("op_complete") == "ops"
    assert T.category_for("restriction") == "alerts"
    assert T.category_for("reports") == "stats"
    # Неизвестный вид — не потеря, а тема «Сервис».
    assert T.category_for("что-то новое") == "system"


def test_topics_off_sends_exactly_as_before():
    pool, bot = _Pool(mode="off"), _Bot()
    _run(T.send(pool, bot, OWNER, "leads", "<b>лид</b>", reply_markup="kb"))
    assert bot.sent == [(OWNER, "<b>лид</b>", {"parse_mode": "HTML", "reply_markup": "kb"})]
    assert bot.created == []


def test_no_settings_row_means_off():
    pool, bot = _Pool(mode=None), _Bot()
    _run(T.send(pool, bot, OWNER, "leads", "x"))
    assert bot.sent[0][0] == OWNER and "message_thread_id" not in bot.sent[0][2]


def test_dm_topics_are_created_once_per_kind_and_reused():
    pool, bot = _Pool(mode="dm"), _Bot()
    _run(T.send(pool, bot, OWNER, "leads", "лид 1"))
    _run(T.send(pool, bot, OWNER, "leads", "лид 2"))
    _run(T.send(pool, bot, OWNER, "op_complete", "операция"))
    assert [c[1] for c in bot.created] == ["💰 Торговля и лиды", "⚙️ Операции"]
    assert all(c[0] == OWNER for c in bot.created)  # темы в личке с ботом
    threads = [s[2]["message_thread_id"] for s in bot.sent]
    assert threads[0] == threads[1] != threads[2]
    assert all(s[0] == OWNER for s in bot.sent)


def test_concurrent_first_notifications_create_one_topic():
    pool, bot = _Pool(mode="dm"), _Bot()

    async def burst():
        await asyncio.gather(*(T.send(pool, bot, OWNER, "restriction", str(i)) for i in range(5)))

    _run(burst())
    assert len(bot.created) == 1
    assert len({s[2]["message_thread_id"] for s in bot.sent}) == 1


def test_project_notification_goes_to_its_branch_with_kind_label():
    pool, bot = _Pool(mode="dm", account_project="Магазин  одежды"), _Bot()
    _run(T.send(pool, bot, OWNER, "leads", "новый заказ", project={"account_id": 5}))
    _run(T.send(pool, bot, OWNER, "restriction", "аккаунт ограничен",
                link={"fn": "openAccount", "arg": 5}))
    assert [c[1] for c in bot.created] == ["🗂 Магазин одежды"]
    assert bot.sent[0][1].startswith("<i>💰 Торговля и лиды</i>\n")
    assert bot.sent[1][1].startswith("<i>🚨 Сбои и защита</i>\n")
    assert bot.sent[0][2]["message_thread_id"] == bot.sent[1][2]["message_thread_id"]


def test_project_branches_can_be_turned_off():
    pool, bot = _Pool(mode="dm", per_project=False, account_project="Магазин"), _Bot()
    _run(T.send(pool, bot, OWNER, "leads", "заказ", project={"account_id": 5}))
    assert [c[1] for c in bot.created] == ["💰 Торговля и лиды"]
    assert bot.sent[0][1] == "заказ"


def test_operation_project_from_network_or_shared_account_label():
    net = _Pool(mode="dm", op={"project_id": "12", "acc_id": None, "account_ids": None},
                network={"id": 12, "name": "Сеть новостей"})
    assert _run(T.resolve_project(net, OWNER, link={"fn": "openOpDetail", "arg": 9})) == \
        {"key": "net:12", "title": "Сеть новостей"}
    same = _Pool(mode="dm", op={"project_id": None, "acc_id": None, "account_ids": "[1, 2]"},
                 op_accounts=["Обувь"])
    assert _run(T.resolve_project(same, OWNER, {"op_id": 9}))["title"] == "Обувь"
    mixed = _Pool(mode="dm", op={"project_id": None, "acc_id": None, "account_ids": "[1, 2]"},
                  op_accounts=["Обувь", "Одежда"])
    assert _run(T.resolve_project(mixed, OWNER, {"op_id": 9})) is None


def test_deleted_topic_is_recreated_once():
    gone = Exception("Bad Request: message thread not found")
    pool, bot = _Pool(mode="dm"), _Bot(fail_send=[None, gone])
    _run(T.send(pool, bot, OWNER, "reports", "сводка 1"))
    first = bot.sent[0][2]["message_thread_id"]
    _run(T.send(pool, bot, OWNER, "reports", "сводка 2"))
    assert len(bot.created) == 2
    assert bot.sent[1][2]["message_thread_id"] != first


def test_unavailable_group_falls_back_to_private_chat_and_says_why():
    kicked = Exception("Forbidden: bot was kicked from the supergroup chat")
    pool, bot = _Pool(mode="group", group=GROUP), _Bot(fail_send=[kicked])
    _run(T.send(pool, bot, OWNER, "op_complete", "итог", reply_markup="kb"))
    assert bot.sent == [(OWNER, "итог", {"parse_mode": "HTML", "reply_markup": "kb"})]
    assert pool.errors and "группе" in pool.errors[-1]


def test_dm_blocked_bot_is_not_swallowed():
    blocked = Exception("Forbidden: bot was blocked by the user")
    pool, bot = _Pool(mode="dm"), _Bot(fail_send=[blocked])
    with pytest.raises(Exception, match="blocked"):
        _run(T.send(pool, bot, OWNER, "leads", "x"))


def test_network_error_is_raised_for_the_callers_retry():
    class TelegramNetworkError(Exception):
        pass

    pool, bot = _Pool(mode="group", group=GROUP), _Bot(fail_send=[TelegramNetworkError("boom")])
    with pytest.raises(TelegramNetworkError):
        _run(T.send(pool, bot, OWNER, "leads", "x"))
    assert bot.sent == []


def test_topic_creation_failure_falls_back_and_pauses_retries():
    off = Exception("Bad Request: the chat is not a forum")
    pool, bot = _Pool(mode="dm"), _Bot(fail_create=off)
    calls = []
    real = bot.create_forum_topic

    async def counting(**kw):
        calls.append(1)
        return await real(**kw)

    bot.create_forum_topic = counting
    _run(T.send(pool, bot, OWNER, "leads", "1"))
    _run(T.send(pool, bot, OWNER, "leads", "2"))
    assert [s[0] for s in bot.sent] == [OWNER, OWNER]
    assert all("message_thread_id" not in s[2] for s in bot.sent)
    assert len(calls) == 1, "без паузы Telegram дёргался бы на каждом уведомлении"
    assert "Threaded Mode" in pool.errors[-1]


def test_group_drops_buttons_telegram_forbids_there():
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

    app = InlineKeyboardButton(text="Открыть", web_app=WebAppInfo(url="https://x.invalid/app"))
    cb = InlineKeyboardButton(text="Ок", callback_data="ok")
    kept = T.group_safe_markup(InlineKeyboardMarkup(inline_keyboard=[[app], [cb, app]]))
    assert [[b.text for b in row] for row in kept.inline_keyboard] == [["Ок"]]
    assert T.group_safe_markup(InlineKeyboardMarkup(inline_keyboard=[[app]])) is None
    pool, bot = _Pool(mode="group", group=GROUP), _Bot()
    _run(T.send(pool, bot, OWNER, "leads", "x",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[app], [cb]])))
    chat, _text, kw = bot.sent[0]
    assert chat == GROUP and [[b.text for b in r] for r in kw["reply_markup"].inline_keyboard] == [["Ок"]]


def test_notify_if_enabled_routes_into_the_topic(monkeypatch):
    from database import db

    async def settings(pool, uid):
        return {p: True for p in db.NOTIFY_PREFS}

    async def no_feed(*a, **k):
        return None

    async def not_quiet(*a, **k):
        return False

    from services import quiet_hours
    monkeypatch.setattr(db, "get_notification_settings", settings)
    monkeypatch.setattr(db, "_feed_record", no_feed)
    monkeypatch.setattr(quiet_hours, "should_hold", not_quiet)
    db._notify_cooldown.clear()
    pool, bot = _Pool(mode="dm"), _Bot()
    assert _run(db.notify_if_enabled(pool, bot, OWNER, "restriction", "аккаунт ограничен"))
    assert bot.created[0][1] == "🚨 Сбои и защита"
    assert bot.sent[0][2]["message_thread_id"] == 101


def test_outbox_redelivery_keeps_the_project_branch():
    from services import notify_outbox

    pool, bot = _Pool(mode="dm"), _Bot()
    _run(notify_outbox._send(bot, OWNER, "итог", None, late=False, pool=pool,
                             pref="op_complete", project={"key": "acc:обувь", "title": "Обувь"}))
    assert bot.created[0][1] == "🗂 Обувь"
    assert bot.sent[0][1].startswith("<i>⚙️ Операции</i>\n")
    assert notify_outbox._project_cols({"key": "acc:обувь", "title": "Обувь"}) == ("acc:обувь", "Обувь")
    assert notify_outbox._project_cols(None) == (None, None)


def test_settings_request_is_validated():
    from services.mini_app_notify_topics import normalize

    assert normalize({"mode": "dm"}) == ({"mode": "dm", "group_chat_id": None, "per_project": True}, None)
    assert normalize({"mode": "group"})[1] == "Выберите группу для тем"
    assert normalize({"mode": "group", "group_chat_id": "-100"})[0]["group_chat_id"] == -100
    assert normalize({"mode": "x"})[1]
    assert normalize({"mode": "dm", "per_project": "yes"})[1]
