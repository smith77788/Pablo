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
        self.titles: dict = {}
        self.group_owner = None
        self.saved_settings: list = []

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
        if q.startswith("SELECT title FROM notification_topic_threads"):
            return self.titles.get((a[0], a[1], a[2]))
        if "FROM notification_topic_settings" in q and "group_chat_id=$1" in q:
            return self.group_owner
        if q.startswith("INSERT INTO notification_topic_threads"):
            key = (a[0], a[1], a[2])
            if key in self.threads:
                return None
            self.threads[key] = a[3]
            self.titles[key] = a[4]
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
        if q.startswith("UPDATE notification_topic_threads SET title"):
            self.titles[(a[0], a[1], a[2])] = a[3]
            return "UPDATE 1"
        if q.startswith("INSERT INTO notification_topic_settings"):
            self.saved_settings.append(a)
            self.settings = {"mode": "group", "group_chat_id": a[1], "per_project": True}
            return "INSERT 0 1"
        raise AssertionError(q)


class _Bot:
    def __init__(self, fail_send=None, fail_create=None):
        self.created: list[tuple] = []
        self.sent: list[tuple] = []
        self.fail_send = list(fail_send or [])
        self.fail_create = fail_create
        self._next = 100
        self.intros: list[tuple] = []
        self.pinned: list[tuple] = []
        self.renamed: list[tuple] = []

    async def pin_chat_message(self, chat_id, message_id, disable_notification=None):
        self.pinned.append((chat_id, message_id))

    async def edit_forum_topic(self, chat_id, message_thread_id, name=None):
        self.renamed.append((chat_id, message_thread_id, name))

    async def create_forum_topic(self, chat_id, name, icon_color=None):
        if self.fail_create:
            raise self.fail_create
        self._next += 1
        self.created.append((chat_id, name, icon_color))
        return SimpleNamespace(message_thread_id=self._next)

    async def send_message(self, chat_id, text, **kw):
        if text.startswith("📌"):
            # Подсказка новой темы — отдельно от уведомлений.
            self.intros.append((chat_id, text, kw.get("message_thread_id")))
            return SimpleNamespace(message_id=900 + len(self.intros))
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

    assert normalize({"mode": "dm"}) == ({"mode": "dm", "group_chat_id": None, "per_project": True,
                                          "categories": None}, None)
    # Все виды — то же, что «по умолчанию»; часть — в порядке тем; пусто при темах — отказ.
    assert normalize({"mode": "dm", "categories": list(T.CATEGORIES)})[0]["categories"] is None
    assert normalize({"mode": "dm", "categories": ["stats", "sales"]})[0]["categories"] == ["sales", "stats"]
    assert normalize({"mode": "dm", "categories": []})[1]
    assert normalize({"mode": "dm", "categories": ["чужое"]})[1]
    assert normalize({"mode": "group"})[1] == "Выберите группу для тем"
    assert normalize({"mode": "group", "group_chat_id": "-100"})[0]["group_chat_id"] == -100
    assert normalize({"mode": "x"})[1]
    assert normalize({"mode": "dm", "per_project": "yes"})[1]


# ── Вторая версия: виды, подсказка, переименование, ссылки, группа, сводка ──


def test_kinds_left_out_stay_in_the_plain_feed():
    pool, bot = _Pool(mode="dm"), _Bot()
    pool.settings["categories"] = ["sales", "alerts"]
    _run(T.send(pool, bot, OWNER, "leads", "лид"))
    _run(T.send(pool, bot, OWNER, "reports", "сводка"))
    assert [c[1] for c in bot.created] == ["💰 Торговля и лиды"]
    assert "message_thread_id" in bot.sent[0][2]
    assert bot.sent[1] == (OWNER, "сводка", {"parse_mode": "HTML", "reply_markup": None})


def test_explicit_kind_beats_the_setting_key():
    pool, bot = _Pool(mode="dm"), _Bot()
    _run(T.send(pool, bot, OWNER, "op_complete", "прокси умер", topic="alerts"))
    assert bot.created[0][1] == "🚨 Сбои и защита"


def test_new_topic_gets_a_pinned_hint_once():
    pool, bot = _Pool(mode="dm"), _Bot()
    _run(T.send(pool, bot, OWNER, "leads", "1"))
    _run(T.send(pool, bot, OWNER, "leads", "2"))
    assert len(bot.intros) == 1 and "Торговля и лиды" in bot.intros[0][1]
    assert bot.intros[0][2] == bot.sent[0][2]["message_thread_id"]
    assert bot.pinned == [(OWNER, 901)]


def test_project_branch_follows_a_renamed_project():
    pool, bot = _Pool(mode="dm", network={"id": 12, "name": "Сеть новостей"}), _Bot()
    _run(T.send(pool, bot, OWNER, "op_complete", "1", project={"network_id": 12}))
    pool.network = {"id": 12, "name": "Новости и обзоры"}
    _run(T.send(pool, bot, OWNER, "op_complete", "2", project={"network_id": 12}))
    assert len(bot.created) == 1, "ветка та же, проект только переименован"
    assert bot.renamed == [(OWNER, 101, "🗂 Новости и обзоры")]
    assert bot.sent[0][2]["message_thread_id"] == bot.sent[1][2]["message_thread_id"]


def test_private_only_notice_never_goes_to_the_group():
    pool, bot = _Pool(mode="group", group=GROUP), _Bot()
    _run(T.send(pool, bot, OWNER, "subscription", "продлите", private_only=True))
    assert bot.sent[0][0] == OWNER and bot.created == []
    T.invalidate()
    dm_pool, dm_bot = _Pool(mode="dm"), _Bot()
    _run(T.send(dm_pool, dm_bot, OWNER, "subscription", "продлите", private_only=True))
    assert dm_bot.created[0][1] == "🛠 Сервис"


def test_topic_links():
    assert T.topic_link("dm", OWNER, 55, "@infra_bot") == "https://t.me/infra_bot/55"
    assert T.topic_link("group", -1001234567890, 7) == "https://t.me/c/1234567890/7"
    assert T.topic_link("group", -5, 7) == ""
    assert T.topic_link("dm", OWNER, 0, "infra_bot") == ""


class _GroupBot(_Bot):
    def __init__(self, *, forum=True, bot_rights=True, actor="administrator"):
        super().__init__()
        self.forum, self.bot_rights, self.actor = forum, bot_rights, actor

    async def get_chat(self, chat_id):
        return SimpleNamespace(id=chat_id, type="supergroup", is_forum=self.forum)

    async def get_me(self):
        return SimpleNamespace(id=1)

    async def get_chat_member(self, chat_id, user_id):
        if user_id == 1:
            return SimpleNamespace(status="administrator", can_manage_topics=self.bot_rights)
        return SimpleNamespace(status=self.actor)


def test_group_binds_itself_and_creates_every_topic():
    pool, bot = _Pool(mode=None), _GroupBot()
    ok, text = _run(T.bind_group(pool, bot, OWNER, GROUP, "Уведомления"))
    assert ok and "подключены" in text
    assert pool.saved_settings[0][:2] == (OWNER, GROUP)
    assert [c[1] for c in bot.created] == [v[0] for v in T.CATEGORIES.values()]
    assert all(c[0] == GROUP for c in bot.created)


@pytest.mark.parametrize("kw,needle", [
    ({"forum": False}, "Темы"), ({"bot_rights": False}, "Управление темами"),
    ({"actor": "member"}, "администратор")])
def test_group_binding_refuses_what_cannot_work(kw, needle):
    pool, bot = _Pool(mode=None), _GroupBot(**kw)
    ok, text = _run(T.bind_group(pool, bot, OWNER, GROUP, "x"))
    assert not ok and needle in text and pool.saved_settings == [] and bot.created == []


def test_someone_elses_topics_group_is_not_taken_over():
    pool, bot = _Pool(mode=None), _GroupBot()
    pool.group_owner = 999
    ok, text = _run(T.bind_group(pool, bot, OWNER, GROUP, "x"))
    assert not ok and "другого владельца" in text and pool.saved_settings == []


def test_night_digest_is_split_by_topic():
    from services import quiet_hours as qh

    rows = [{"pref": "leads", "text": "лид", "created_at": None},
            {"pref": "restriction", "text": "бан", "created_at": None},
            {"pref": "reports", "text": "отчёт", "created_at": None}]
    parts = qh.split_by_topic(rows)
    assert [k for k, _ in parts] == ["sales", "alerts", "stats"]
    left = qh.split_by_topic(rows, frozenset({"sales"}))
    assert [(k, len(v)) for k, v in left] == [("", 2), ("sales", 1)]
    pool, bot = _Pool(mode="dm"), _Bot()
    _run(qh._send_digest(pool, bot, OWNER, rows, "23:00–08:00", daily=False))
    assert [c[1] for c in bot.created] == ["💰 Торговля и лиды", "🚨 Сбои и защита",
                                           "📊 Статистика и отчёты"]
    assert len(bot.sent) == 3 and all("message_thread_id" in s[2] for s in bot.sent)


def test_topics_command_in_a_group_binds_it_and_answers_there():
    from bot.handlers import notify_topics_setup as H

    answers = []
    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=OWNER, is_bot=False),
        chat=SimpleNamespace(id=GROUP, title="Уведомления", type="supergroup"),
        answer=lambda text, **kw: _record(answers, text))
    pool, bot = _Pool(mode=None), _GroupBot()
    _run(H.cmd_topics_in_group(msg, bot, pool))
    assert answers and "подключены" in answers[0]
    assert pool.saved_settings and pool.saved_settings[0][1] == GROUP


async def _record(box, text):
    box.append(text)


def test_topics_router_is_in_the_dispatcher_before_the_general_start():
    import pathlib
    main = (pathlib.Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert main.index("notify_topics_handler.router") < main.index("bm_handler.router")


# ── Уведомления через Bot API (куратор, разбор диалогов, адрес агента, сбой ИИ) ──

class _ApiCalls:
    """Вызов Bot API `call(method, **params)`: отвечает как Telegram и всё запоминает."""

    def __init__(self, fail_thread=False):
        self.calls: list[tuple[str, dict]] = []
        self.fail_thread = fail_thread
        self._next = 300

    async def __call__(self, method, **params):
        self.calls.append((method, params))
        if method == "createForumTopic":
            self._next += 1
            return {"ok": True, "result": {"message_thread_id": self._next}}
        if method == "sendMessage" and self.fail_thread and params.get("message_thread_id"):
            return {"ok": False, "description": "Bad Request: chat not found"}
        return {"ok": True, "result": {"message_id": len(self.calls)}}

    def sent(self):
        return [p for m, p in self.calls
                if m == "sendMessage" and not str(p.get("text", "")).startswith("📌")]


def test_api_bot_routes_to_the_kind_topic_and_keeps_buttons():
    pool = _Pool(mode="group", group=GROUP)
    api = _ApiCalls()
    kb = {"inline_keyboard": [[{"text": "🧠 Разобрать", "callback_data": "kbc:menu:0"}]]}
    _run(T.send(pool, T.ApiBot(api), OWNER, "advice", "совет", reply_markup=kb))
    (msg,) = api.sent()
    assert msg["chat_id"] == GROUP and msg["message_thread_id"] == 301
    assert msg["reply_markup"] == kb
    assert ("createForumTopic", {"chat_id": GROUP, "name": T.CATEGORIES["advice"][0],
                                 "icon_color": T.CATEGORIES["advice"][1]}) in api.calls


def test_api_bot_turns_aiogram_markup_into_plain_json():
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    pool = _Pool(mode="group", group=GROUP)
    api = _ApiCalls()
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Да", callback_data="y")]])
    _run(T.send(pool, T.ApiBot(api), OWNER, "advice", "совет", reply_markup=kb))
    (msg,) = api.sent()
    (row,) = msg["reply_markup"]["inline_keyboard"]
    (button,) = row
    # Набор может добавить кнопке оформление (style), поэтому сверяем суть.
    assert isinstance(button, dict)
    assert button["text"] == "Да" and button["callback_data"] == "y"


def test_group_drops_web_app_buttons_in_plain_json_markup():
    kb = {"inline_keyboard": [[{"text": "Открыть", "web_app": {"url": "https://x"}},
                               {"text": "Ок", "callback_data": "ok"}],
                              [{"text": "Только приложение", "web_app": {"url": "https://y"}}]]}
    assert T.group_safe_markup(kb) == {"inline_keyboard": [[{"text": "Ок", "callback_data": "ok"}]]}
    only_app = {"inline_keyboard": [[{"text": "Открыть", "web_app": {"url": "https://x"}}]]}
    assert T.group_safe_markup(only_app) is None
    plain = {"inline_keyboard": [[{"text": "Ок", "callback_data": "ok"}]]}
    assert T.group_safe_markup(plain) is plain


def test_send_api_off_is_the_old_direct_message(monkeypatch):
    from services import bot_api
    calls = []

    async def fake_call(http, token, method, **params):
        calls.append((token, method, params))
        return {"ok": True, "result": {"message_id": 1}}

    monkeypatch.setattr(bot_api, "_call", fake_call)
    ok = _run(T.send_api(_Pool(mode="off"), object(), "TOKEN", OWNER, "leads", "лид"))
    assert ok is True
    # None bot_api не отправляет: сверяем то, что уйдёт в Telegram.
    sent = [(t, m, {k: v for k, v in p.items() if v is not None}) for t, m, p in calls]
    assert sent == [("TOKEN", "sendMessage",
                     {"chat_id": OWNER, "text": "лид", "parse_mode": "HTML"})]


def test_send_api_refusal_is_false_not_an_exception(monkeypatch):
    from services import bot_api

    async def fake_call(http, token, method, **params):
        return {"ok": False, "description": "Forbidden: bot was blocked by the user"}

    monkeypatch.setattr(bot_api, "_call", fake_call)
    assert _run(T.send_api(_Pool(mode="off"), object(), "TOKEN", OWNER, "leads", "лид")) is False


def test_send_api_gone_group_falls_back_to_the_private_chat(monkeypatch):
    from services import bot_api
    api = _ApiCalls(fail_thread=True)

    async def fake_call(http, token, method, **params):
        return await api(method, **params)

    monkeypatch.setattr(bot_api, "_call", fake_call)
    pool = _Pool(mode="group", group=GROUP)
    assert _run(T.send_api(pool, object(), "TOKEN", OWNER, "deploy", "сбой ИИ",
                           topic="alerts")) is True
    last = api.sent()[-1]
    assert last["chat_id"] == OWNER and last["message_thread_id"] is None
    assert pool.errors, "причина видна на экране настроек"


class _PhotoBot(_Bot):
    def __init__(self, fail_photo=False):
        super().__init__()
        self.photos: list[tuple] = []
        self.fail_photo = fail_photo

    async def send_photo(self, chat_id, photo, caption=None, **kw):
        if self.fail_photo and kw.get("message_thread_id"):
            raise RuntimeError("Bad Request: not enough rights to send photos")
        self.photos.append((chat_id, photo, kw.get("message_thread_id")))
        return SimpleNamespace(message_id=1)


def test_photo_goes_to_the_same_topic_as_its_text():
    pool = _Pool(mode="group", group=GROUP)
    bot = _PhotoBot()
    _run(T.send_photo(pool, bot, OWNER, "op_complete", "FILE", caption="к черновику"))
    _run(T.send(pool, bot, OWNER, "op_complete", "черновик"))
    assert bot.photos == [(GROUP, "FILE", 101)]
    assert bot.sent[-1][2]["message_thread_id"] == 101


def test_photo_refused_in_topic_still_reaches_the_owner():
    pool = _Pool(mode="group", group=GROUP)
    bot = _PhotoBot(fail_photo=True)
    _run(T.send_photo(pool, bot, OWNER, "op_complete", "FILE"))
    assert bot.photos == [(OWNER, "FILE", None)]


# ── Кто шлёт через темы (охранник: новый путь мимо тем виден в тесте) ─────────

def test_owner_notifications_go_through_topics():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1]
    must = {
        "services/sales_curator.py": "notify_topics.send_api(",
        "services/sales_qc.py": "notify_topics.send_api(",
        "services/agent_address.py": "notify_topics.send_api(",
        "services/ai_watch.py": "notify_topics.send_api(",
        "services/channel_admin.py": "notify_topics.send_photo(",
        "services/mp_shop.py": "notify_topics.send(",
        "bot/handlers/mp_shop_pay.py": 'pref="mp_shop"',
        "services/deploy_notifier.py": "notify_topics.send(",
        "services/payment_webhook.py": "notify_topics.send(",
        "services/telegram_updates_watch.py": "notify_topics.send(",
    }
    missing = [f for f, mark in must.items() if mark not in (root / f).read_text("utf-8")]
    assert not missing, missing


# ── Режимы тем: со звуком, без звука, сводкой раз в час ─────────────────────

class _ModePool(_Pool):
    """Пул с режимами тем: помнит отложенное в сводку и счётчики."""

    def __init__(self, modes=None, **kw):
        super().__init__(mode="group", group=GROUP, **kw)
        self.settings["topic_modes"] = dict(modes or {})
        self.held: list[tuple] = []
        self.counted: list[tuple] = []

    async def execute(self, q, *a):
        if q.startswith("INSERT INTO notification_topic_held"):
            self.held.append(a)
            return "INSERT 0 1"
        if q.startswith("INSERT INTO notification_topic_counts"):
            self.counted.append((a[1], a[2]))
            return "INSERT 0 1"
        return await super().execute(q, *a)


def test_loud_topic_rings_as_before():
    pool, bot = _ModePool(), _Bot()
    _run(T.send(pool, bot, OWNER, "advice", "совет"))
    assert "disable_notification" not in bot.sent[-1][2]
    assert pool.counted == [("c:advice", 1)]


def test_quiet_topic_arrives_without_sound():
    pool, bot = _ModePool({"c:advice": "quiet"}), _Bot()
    _run(T.send(pool, bot, OWNER, "advice", "совет"))
    assert bot.sent[-1][2]["disable_notification"] is True
    # Другая тема звучит как раньше.
    _run(T.send(pool, bot, OWNER, "leads", "лид"))
    assert "disable_notification" not in bot.sent[-1][2]


def test_batch_topic_holds_plain_notifications_for_the_hourly_digest():
    pool, bot = _ModePool({"c:stats": "batch"}), _Bot()
    res = _run(T.send(pool, bot, OWNER, "reports", "<b>отчёт</b>"))
    assert res is T.HELD
    assert bot.sent == []
    assert pool.held == [(OWNER, GROUP, "c:stats", "reports", "<b>отчёт</b>")]
    assert pool.counted == [("c:stats", 1)]


def test_batch_topic_sends_buttons_at_once_but_silently():
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Да", callback_data="y")]])
    pool, bot = _ModePool({"c:stats": "batch"}), _Bot()
    _run(T.send(pool, bot, OWNER, "reports", "отчёт", reply_markup=kb))
    assert pool.held == []
    assert bot.sent[-1][2]["disable_notification"] is True


def test_caller_that_needs_the_message_is_never_batched():
    pool, bot = _ModePool({"c:sales": "batch"}), _Bot()
    msg = _run(T.send(pool, bot, OWNER, "crm_inbox", "входящие", batchable=False))
    assert msg.message_id == 1 and pool.held == []


def test_batch_hold_failure_sends_at_once():
    class _Broken(_ModePool):
        async def execute(self, q, *a):
            if q.startswith("INSERT INTO notification_topic_held"):
                raise RuntimeError("база недоступна")
            return await super().execute(q, *a)

    pool, bot = _Broken({"c:stats": "batch"}), _Bot()
    _run(T.send(pool, bot, OWNER, "reports", "отчёт"))
    assert bot.sent and bot.sent[-1][1] == "отчёт"


def test_new_topic_hint_carries_mode_buttons():
    pool, bot = _ModePool(), _Bot()
    created = []

    async def send_message(chat_id, text, **kw):
        if text.startswith("📌"):
            created.append(kw.get("reply_markup"))
        return SimpleNamespace(message_id=5)

    bot.send_message = send_message
    _run(T.send(pool, bot, OWNER, "advice", "совет"))
    (kb,) = created
    datas = [b.callback_data for b in kb.inline_keyboard[0]]
    assert datas == ["ntm:l:101", "ntm:q:101", "ntm:b:101"]
    assert kb.inline_keyboard[0][0].text.startswith("✅")


def test_mode_callback_parsing():
    assert T.parse_mode_callback("ntm:q:123") == ("quiet", 123)
    assert T.parse_mode_callback("ntm:b:7") == ("batch", 7)
    for bad in ("ntm:x:1", "ntm:q:", "ntm:q:abc", "kbc:menu:0", "", None):
        assert T.parse_mode_callback(bad) is None


def test_topic_modes_ignore_unknown_values():
    assert T.parse_topic_modes('{"c:sales": "quiet", "c:ops": "loud", "c:x": "boom"}') == {
        "c:sales": "quiet"}
    assert T.parse_topic_modes(None) == {}
    assert T.parse_topic_modes("not json") == {}


def test_digest_splits_long_runs_and_keeps_html_whole():
    parts = T.digest_parts(["<b>один</b>", "два"])
    assert parts == ["🗂 <b>Сводка за час</b> · 2 уведомления\n\n▪️ <b>один</b>\n\n▪️ два"]
    many = T.digest_parts(["x" * 1000] * 9, budget=3800)
    assert len(many) == 3 and all(len(p) <= 3800 for p in many)
    assert many[1].startswith("🗂 <b>Сводка, продолжение</b>")
    huge = T.digest_parts(["<b>" + "я" * 5000 + "</b>"], budget=3800)
    assert len(huge) == 1 and "<b>" not in huge[0].split("\n\n", 1)[1]
    assert huge[0].endswith("…")


def test_plural_forms():
    assert [T._plural(n) for n in (1, 2, 5, 11, 21, 22, 25, 112)] == [
        "уведомление", "уведомления", "уведомлений", "уведомлений", "уведомление",
        "уведомления", "уведомлений", "уведомлений"]


# ── Смена режима из самой темы (кнопка или /quiet) ──────────────────────────

class _OwnPool(_ModePool):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.threads[(OWNER, GROUP, "c:stats")] = 55
        self.mode_writes: list[tuple] = []

    async def fetchval(self, q, *a):
        if q.startswith("SELECT topic_key FROM notification_topic_threads"):
            for (o, c, k), t in self.threads.items():
                if (o, c, t) == (a[0], a[1], a[2]):
                    return k
            return None
        return await super().fetchval(q, *a)

    async def execute(self, q, *a):
        if q.startswith("UPDATE notification_topic_settings SET topic_modes"):
            self.mode_writes.append(a)
            return "UPDATE 1"
        return await super().execute(q, *a)


def test_owner_changes_mode_inside_own_topic():
    pool = _OwnPool()
    ok, text = _run(T.change_mode_here(pool, OWNER, GROUP, 55, "quiet"))
    assert ok and "без звука" in text
    assert pool.mode_writes == [(OWNER, "c:stats", "quiet")]
    ok, _ = _run(T.change_mode_here(pool, OWNER, GROUP, 55, "loud"))
    assert ok and pool.mode_writes[-1] == (OWNER, "c:stats")


def test_mode_change_refuses_strangers_and_foreign_topics():
    pool = _OwnPool()
    # Участник группы без своих тем.
    T.invalidate()
    stranger = _run(T.change_mode_here(_Pool(mode=None), 999, GROUP, 55, "quiet"))
    assert stranger[0] is False
    # Владелец, но в чужом чате.
    assert _run(T.change_mode_here(pool, OWNER, -100555, 55, "quiet"))[0] is False
    # Владелец в своей группе, но не в теме уведомлений.
    assert _run(T.change_mode_here(pool, OWNER, GROUP, 77, "quiet"))[0] is False
    assert _run(T.change_mode_here(pool, OWNER, GROUP, None, "quiet"))[0] is False
    assert pool.mode_writes == []


def test_mode_handlers_are_registered():
    from bot.handlers import notify_topics_setup as h
    names = {getattr(x.callback, "__name__", "") for x in h.router.callback_query.handlers}
    assert "cb_topic_mode" in names
    names = {getattr(x.callback, "__name__", "") for x in h.router.message.handlers}
    assert "cmd_topic_mode" in names


def test_batch_digest_loop_is_started():
    import pathlib
    main = (pathlib.Path(__file__).resolve().parents[1] / "main.py").read_text("utf-8")
    assert "_notify_topics.run_batches" in main


class _IconBot(_Bot):
    """Бот, у которого Telegram отдаёт список значков тем."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.icon_ids: list = []

    async def get_forum_topic_icon_stickers(self):
        return [SimpleNamespace(emoji="💰", custom_emoji_id="I-money"),
                SimpleNamespace(emoji="⚙️", custom_emoji_id="I-gear"),
                SimpleNamespace(emoji="❗", custom_emoji_id="I-alert")]

    async def create_forum_topic(self, chat_id, name, icon_color=None, icon_custom_emoji_id=None):
        self.icon_ids.append(icon_custom_emoji_id)
        return await super().create_forum_topic(chat_id, name, icon_color)

    async def edit_forum_topic(self, chat_id, message_thread_id, name=None, icon_custom_emoji_id=None):
        self.icon_ids.append(icon_custom_emoji_id)
        await super().edit_forum_topic(chat_id, message_thread_id, name)


@pytest.fixture
def _no_icon_cache():
    from services import notify_topic_icons as I
    I._CACHE.update(icons=None, at=0.0)
    yield I
    I._CACHE.update(icons=None, at=0.0)


def test_topics_get_telegram_icons_instead_of_colour_dots(_no_icon_cache):
    """27.12: владелец хочет у тем бота значки. Свои премиум-эмодзи бот ставить не
    может (Telegram пускает только свой список) — берём ближайший из списка, а
    эмодзи из названия убираем, чтобы он не стоял дважды."""
    pool, bot = _Pool(mode="dm"), _IconBot()
    _run(T.send(pool, bot, OWNER, "leads", "лид"))
    _run(T.send(pool, bot, OWNER, "restriction", "сбой"))      # 🚨 → ближайший ❗
    _run(T.send(pool, bot, OWNER, "reports", "сводка"))        # 📊 в списке нет
    names = [c[1] for c in bot.created]
    assert names == ["Торговля и лиды", "Сбои и защита", "📊 Статистика и отчёты"]
    assert bot.icon_ids == ["I-money", "I-alert", None]


def test_old_topics_get_their_icon_once(_no_icon_cache):
    pool, bot = _Pool(mode="dm"), _IconBot()
    _run(T.send(pool, _Bot(), OWNER, "leads", "лид 1"))         # создана до значков
    assert pool.titles[(OWNER, OWNER, "c:sales")] == "💰 Торговля и лиды"
    _run(T.send(pool, bot, OWNER, "leads", "лид 2"))
    _run(T.send(pool, bot, OWNER, "leads", "лид 3"))
    assert bot.renamed == [(OWNER, 101, "Торговля и лиды")] and bot.icon_ids == ["I-money"]
    assert pool.titles[(OWNER, OWNER, "c:sales")] == "Торговля и лиды"
