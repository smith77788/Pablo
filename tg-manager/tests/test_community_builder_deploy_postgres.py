"""Community Builder на ЖИВОЙ базе: развёртывание, повтор, правка, прерывание.

Telegram подменён моделью форум-супергруппы (`FakeForum`): она хранит топики,
сообщения, закрепы, права и считает каждый вызов Bot API. Весь наш код —
журнал `cb_deploy_items`, план, исполнитель, «Охрана чатов» — настоящий.

Что доказываем:
  1. Первый прогон шаблона Infragram Society создаёт ровно 16 топиков (General
     переименовывается, не создаётся), описания, стартовые материалы, правила,
     навигацию, закрепы, права, команды и включает приветствие в охране.
  2. Повторный прогон не создаёт НИ ОДНОГО топика и сообщения.
  3. Правка текста материала правит сообщение на месте (editMessageText),
     а не публикует второе.
  4. Строка, занятая до создания и не завершённая (процесс умер между
     вызовом Telegram и записью), повтор НЕ пересоздаёт — до решения владельца.
  5. Удалённый руками топик создаётся заново вместе со своими сообщениями.
  6. Выборочное развёртывание трогает только выбранную часть.
"""
from __future__ import annotations

import asyncio
import json
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993871
CHAT = -1009938710001
BOT_ID = 777000111
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


class FakeForum:
    """Модель супергруппы с темами — ровно те методы Bot API, что зовёт движок."""

    def __init__(self):
        self.topics: dict[int, dict] = {}
        self.messages: dict[int, dict] = {}
        self.pinned: set[int] = set()
        self.calls: list[str] = []
        self.next_id = 100
        self.title = "Старое название"
        self.description = ""
        self.permissions = None
        self.photo = None
        self.general_name = "General"
        self.general_closed = False
        self.commands = None
        self.fail_on: set[str] = set()

    def _id(self):
        self.next_id += 1
        return self.next_id

    async def call(self, method, **p):
        from services.community_builder import TgError
        self.calls.append(method)
        if method in self.fail_on:
            raise TgError("Bad Request: not enough rights")
        if method == "getChat":
            return {"id": CHAT, "type": "supergroup", "title": self.title, "is_forum": True,
                    "description": self.description}
        if method == "getChatMember":
            return {"status": "administrator", "can_change_info": True, "can_pin_messages": True,
                    "can_manage_topics": True, "can_delete_messages": True,
                    "can_restrict_members": True, "can_invite_users": True}
        if method == "getForumTopicIconStickers":
            return [{"emoji": "📊", "custom_emoji_id": "5350305691942788490"}]
        if method == "setChatTitle":
            self.title = p["title"]
            return True
        if method == "setChatDescription":
            self.description = p["description"]
            return True
        if method == "setChatPermissions":
            self.permissions = p["permissions"]
            return True
        if method == "editGeneralForumTopic":
            self.general_name = p["name"]
            return True
        if method in ("closeGeneralForumTopic", "reopenGeneralForumTopic"):
            self.general_closed = method.startswith("close")
            return True
        if method == "createForumTopic":
            tid = self._id()
            self.topics[tid] = {"name": p["name"], "closed": False, "icon": p.get("icon_custom_emoji_id")}
            return {"message_thread_id": tid, "name": p["name"]}
        if method == "editForumTopic":
            if p["message_thread_id"] not in self.topics:
                raise TgError("Bad Request: TOPIC_ID_INVALID")
            self.topics[p["message_thread_id"]]["name"] = p["name"]
            return True
        if method in ("closeForumTopic", "reopenForumTopic"):
            if p["message_thread_id"] not in self.topics:
                raise TgError("Bad Request: TOPIC_ID_INVALID")
            self.topics[p["message_thread_id"]]["closed"] = method.startswith("close")
            return True
        if method in ("sendMessage", "sendRichMessage"):
            tid = p.get("message_thread_id")
            if tid is not None and tid not in self.topics:
                raise TgError("Bad Request: message thread not found")
            mid = self._id()
            text = p["text"] if method == "sendMessage" else p["rich_message"]["html"]
            self.messages[mid] = {"thread": tid, "text": text}
            return {"message_id": mid}
        if method == "editMessageText":
            if p["message_id"] not in self.messages:
                raise TgError("Bad Request: message to edit not found")
            if self.messages[p["message_id"]]["text"] == p["text"]:
                raise TgError("Bad Request: message is not modified")
            self.messages[p["message_id"]]["text"] = p["text"]
            return True
        if method == "pinChatMessage":
            self.pinned.add(p["message_id"])
            return True
        if method == "setMyCommands":
            self.commands = p["commands"]
            return True
        if method == "sendPoll":
            mid = self._id()
            self.messages[mid] = {"thread": p.get("message_thread_id"), "poll": p["question"]}
            return {"message_id": mid}
        raise AssertionError(f"неожиданный метод {method}")

    async def set_chat_photo(self, chat_id, photo):
        self.calls.append("setChatPhoto")
        assert photo[:4] == b"\x89PNG"
        self.photo = photo


def _hooks():
    from services.community_builder import Hooks

    async def no(*a, **k):
        return False

    async def nop(*a, **k):
        return None

    return Hooks(is_cancelled=no, progress=nop, declare_total=nop, pause=nop)


async def _clean(p):
    await p.execute("DELETE FROM cb_communities WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM cb_templates WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM guard_chats WHERE chat_id=$1", CHAT)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_clean(p))
    yield p
    _run(_clean(p))
    _run(p.close())


@pytest.fixture
def community(pool):
    from services import community_builder as cb
    _run(_clean(pool))
    com = _run(cb.create_community(pool, OWNER, CHAT, "infragram_society",
                                   chat_info={"title": "Старое название"}))
    return com


def _deploy(pool, tg, com, op_id=1, **kw):
    from services import community_builder as cb
    return _run(cb.run_deploy(pool, tg, owner_id=OWNER, community_id=com["id"], op_id=op_id,
                              bot_id=BOT_ID, hooks=_hooks(), **kw))


def test_first_deploy_builds_the_whole_society(pool, community):
    from services import chat_guard
    tg = FakeForum()
    res = _deploy(pool, tg, community)
    assert res["status"] == "done", res
    assert res["failed"] == 0
    # 17 разделов: General переименован, остальные 16 — новые топики.
    assert len(tg.topics) == 16
    assert tg.general_name == "💬 General"
    names = {t["name"] for t in tg.topics.values()}
    # У «Traffic & Arbitrage» нашлась иконка Telegram — эмодзи в названии не дублируется.
    assert "Traffic & Arbitrage" in names and "📌 Headquarters" in names
    # Закрытые разделы: пишут только админы.
    closed = {t["name"] for t in tg.topics.values() if t["closed"]}
    assert {"📌 Headquarters", "📢 Announcements", "🧠 Knowledge Base", "🛒 Marketplace"} <= closed
    # Сообщения: описание каждого раздела + 25 стартовых материалов + правила + навигация.
    assert len(tg.messages) == 17 + 25 + 1 + 1
    assert tg.title == "Infragram Society"
    assert tg.description.startswith("Сообщество практиков")
    assert tg.photo is not None
    assert tg.permissions and tg.permissions["can_send_messages"] is True
    assert tg.commands and any(c["command"] == "find" for c in tg.commands)
    # Правила лежат в Headquarters и закреплены.
    hq = next(tid for tid, t in tg.topics.items() if t["name"] == "📌 Headquarters")
    # Разделы уходят с HTML-разметкой (жирный заголовок), читатель видит текст без тегов.
    rules = [mid for mid, m in tg.messages.items()
             if m["thread"] == hq and re.sub(r"<[^>]+>", "", m["text"]).startswith("Правила")]
    assert rules and rules[0] in tg.pinned
    # Приветствие и модерация — в «Охране чатов».
    g = _run(chat_guard.get_chat(pool, CHAT))
    assert g and g["is_active"] and "Infragram Society" in g["settings"]["welcome_text"]
    assert g["settings"]["captcha"] is True
    row = _run(pool.fetchrow("SELECT status, last_result FROM cb_communities WHERE id=$1", community["id"]))
    assert row["status"] == "deployed"
    assert json.loads(row["last_result"])["done"] == res["ok"]


def test_second_run_creates_nothing(pool, community):
    tg = FakeForum()
    _deploy(pool, tg, community)
    topics, msgs = len(tg.topics), len(tg.messages)
    tg.calls.clear()
    res = _deploy(pool, tg, community, op_id=2)
    assert res["status"] == "done"
    assert len(tg.topics) == topics and len(tg.messages) == msgs
    assert "createForumTopic" not in tg.calls and "sendMessage" not in tg.calls
    assert res["ok"] == 0, "без изменений — ни одного действия, кроме проверки группы"


def test_edit_updates_in_place(pool, community):
    from services import community_builder as cb
    tg = FakeForum()
    _deploy(pool, tg, community)
    cfg = _run(cb.get_community(pool, OWNER, community["id"]))["config"]
    cfg["sections"][3]["posts"][0]["body"] += "\n\nДополнение редакции."
    cfg["sections"][3]["title"] = "Traffic"
    _run(cb.save_config(pool, OWNER, community["id"], cfg))
    plan = cb.plan(cfg, _run(cb.deploy_items(pool, community["id"])))
    upd = {p["key"] for p in plan if p["action"] == "update"}
    assert f"post:traffic:{cfg['sections'][3]['posts'][0]['key']}" in upd
    assert "topic:traffic" in upd and "navigation" in upd
    msgs = len(tg.messages)
    tg.calls.clear()
    res = _deploy(pool, tg, community, op_id=3)
    assert res["status"] == "done"
    assert len(tg.messages) == msgs, "правка не публикует второе сообщение"
    assert tg.calls.count("editMessageText") >= 2   # материал + описание раздела + навигация
    assert "createForumTopic" not in tg.calls
    assert any(t["name"] == "Traffic" for t in tg.topics.values())


def test_interrupted_creation_is_not_repeated(pool, community):
    from services import community_builder as cb
    # Процесс умер после занятия ключа и до записи id: создан ли топик — неизвестно.
    _run(pool.execute(
        "INSERT INTO cb_deploy_items(community_id, item_key, kind, status) VALUES($1,'topic:security','topic','claimed')",
        community["id"]))
    tg = FakeForum()
    res = _deploy(pool, tg, community)
    assert res["status"] == "partial"
    assert res["blocked"] >= 1
    assert not any(t["name"] == "🛡 Security" for t in tg.topics.values()), "прерванное не пересоздаётся само"
    # Решение владельца — пересоздать.
    res = _deploy(pool, tg, community, op_id=2, force_keys=["topic:security"])
    assert any(t["name"] == "🛡 Security" for t in tg.topics.values())
    items = _run(cb.deploy_items(pool, community["id"]))
    assert items["topic:security"]["status"] == "done"


def test_deleted_topic_is_recreated_with_its_messages(pool, community):
    tg = FakeForum()
    _deploy(pool, tg, community)
    jobs = next(tid for tid, t in tg.topics.items() if t["name"] == "💼 Jobs & Opportunities")
    del tg.topics[jobs]
    for mid in [m for m, v in tg.messages.items() if v["thread"] == jobs]:
        del tg.messages[mid]
    # Меняем название, чтобы прогон дошёл до editForumTopic и узнал об удалении.
    from services import community_builder as cb
    cfg = _run(cb.get_community(pool, OWNER, community["id"]))["config"]
    for s in cfg["sections"]:
        if s["key"] == "jobs":
            s["title"] = "Jobs"
    _run(cb.save_config(pool, OWNER, community["id"], cfg))
    res = _deploy(pool, tg, community, op_id=2)
    # Описание и материал раздела ссылались на удалённый топик — их журнал
    # стёрт вместе с ним, и они создаются в новом топике.
    new = next(tid for tid, t in tg.topics.items() if t["name"] == "💼 Jobs")
    assert [m for m in tg.messages.values() if m["thread"] == new], res
    assert res["failed"] == 0, res


def test_selective_deploy_touches_only_chosen_part(pool, community):
    tg = FakeForum()
    res = _deploy(pool, tg, community, only=["group"])
    assert res["status"] == "done"
    assert tg.title == "Infragram Society"
    assert not tg.topics and not tg.messages


def test_telegram_refusal_is_reported_and_retried(pool, community):
    tg = FakeForum()
    tg.fail_on = {"setChatPermissions"}
    res = _deploy(pool, tg, community)
    assert res["status"] == "partial" and res["failed"] == 1
    row = _run(pool.fetchrow("SELECT last_result FROM cb_communities WHERE id=$1", community["id"]))
    failed = [i for i in json.loads(row["last_result"])["items"] if i["result"] == "failed"]
    assert failed[0]["note"] == "у бота нет нужного права администратора в группе"
    tg.fail_on = set()
    res = _deploy(pool, tg, community, op_id=2)
    assert res["status"] == "done" and res["ok"] == 1


def test_publish_listing_marks_before_sending(pool, community):
    from services import community_builder as cb
    from services import community_society as soc
    tg = FakeForum()
    _deploy(pool, tg, community)
    lst = _run(soc.create_listing(pool, community["id"], "offer", title="Закупка рекламы в 30 каналах",
                                  body="Ниша финансы", author_user_id=5001, author_name="Иван"))
    _run(soc.moderate_listing(pool, community["id"], lst["id"], "approve"))
    params = {"community_id": community["id"], "target": "listing", "id": lst["id"]}
    res = _run(cb.run_publish(pool, tg, owner_id=OWNER, params=params, hooks=_hooks()))
    assert res["status"] == "done" and res["ok"] == 1
    market = next(tid for tid, t in tg.topics.items() if t["name"] == "🛒 Marketplace")
    sent = [m for m in tg.messages.values() if m["thread"] == market and "Закупка рекламы" in m.get("text", "")]
    assert len(sent) == 1
    # Повтор операции (рестарт воркера) — второго сообщения нет.
    res = _run(cb.run_publish(pool, tg, owner_id=OWNER, params=params, hooks=_hooks()))
    assert res.get("skipped") == 1
    assert len([m for m in tg.messages.values() if "Закупка рекламы" in m.get("text", "")]) == 1


def test_members_reputation_and_digest(pool, community):
    from services import community_ai as cai
    from services import community_society as soc
    cid = community["id"]
    _run(soc.touch_member(pool, cid, 1, username="a", full_name="Анна", joined=True))
    _run(soc.update_profile(pool, cid, 1, soc.parse_profile_text(
        "Специализация: закупка трафика\nКомпания: TrafficLab\nИщу: разработчика ботов\nИнтересы: трафик, боты\nВидимость: публичная")))
    _run(soc.touch_member(pool, cid, 2, username="b", full_name="Борис", joined=True))
    _run(soc.update_profile(pool, cid, 2, {**soc.parse_profile_text("разработчик ботов; BotForge; делаю ботов"), "visibility": "public"}))
    assert _run(soc.give_rep(pool, cid, 1, 2))["ok"] is True
    assert _run(soc.give_rep(pool, cid, 1, 2))["ok"] is False, "одна благодарность на пару в сутки"
    assert _run(soc.give_rep(pool, cid, 2, 2))["ok"] is False
    found = _run(soc.find_specialists(pool, cid, "бот"))
    assert [m["tg_user_id"] for m in found] == [2]
    pairs = _run(cai.match_partners(pool, cid))
    assert pairs and pairs[0]["seeker_id"] == 1 and pairs[0]["partner_id"] == 2
    _run(soc.record_activity(pool, cid, None, joins=2))
    com = {**community, "config": community["config"], "ai_settings": {}}
    d1 = _run(cai.build_digest(pool, com, "daily"))
    assert d1 and "Анна" in d1["body"] and "Борис" in d1["body"]
    assert _run(cai.build_digest(pool, com, "daily")) is None, "один дайджест на период"
