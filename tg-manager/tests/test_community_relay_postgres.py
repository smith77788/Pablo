"""Вопрос-приглашение и самостоятельный куратор знаний на ЖИВОЙ базе.

Доказываем:
  1. Зовут только подходящих, открытых к знакомствам и не чаще предела; себя,
     скрытых, ушедших и заблокированных — никогда.
  2. Полный путь через обработчики чата: вопрос → зов → ответ реплаем → кнопка
     автора → репутация и кандидат в базу. Чужое нажатие и повтор не проходят.
  3. Гость по ссылке видит вопрос без имён и дверь в чат; выключенная пересылка
     закрывает и старые ссылки. «Вступили» считает только новых людей.
  4. Сбой модели людей не дёргает.
  5. Куратор сам принимает, отклоняет и помечает устаревшее; без ответа модели
     ничего не решает; чужой материал с тем же заголовком не переписывает.
"""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest
from aiogram.dispatcher.event.bases import SkipHandler

from tests.test_community_brain_agents_postgres import _fake_ai
from tests.test_community_builder_deploy_postgres import (  # noqa: F401 — фикстуры
    CHAT, _run, community, pool,
)

ASKER, LAWYER, HIDDEN, CLOSED = 501, 502, 503, 504
Q = "Как оформить договор с подрядчиком на разработку?"
A = "Берите договор авторского заказа и сразу прописывайте передачу прав после оплаты."


class FakeBot:
    def __init__(self, members=()):
        self.members, self.markups, self.invites = set(members), [], 0

    async def get_me(self):
        return NS(username="testbot")

    async def edit_message_reply_markup(self, *, chat_id, message_id, reply_markup):
        self.markups.append((message_id, reply_markup))

    async def get_chat_member(self, chat_id, user_id):
        return NS(status="member" if user_id in self.members else "left")

    async def create_chat_invite_link(self, chat_id, name):
        self.invites += 1
        return NS(invite_link="https://t.me/+secret")


class Msg:
    """Сообщение группы: ровно то, что читает обработчик."""
    is_topic_message = False
    message_thread_id = None
    caption = None

    def __init__(self, mid, uid, name, text, reply_to=None, reply_from=None):
        self.message_id, self.text, self.sent = mid, text, []
        self.chat = NS(id=CHAT, type="supergroup")
        self.from_user = NS(id=uid, is_bot=False, username="", full_name=name, first_name=name, last_name="")
        self.reply_to_message = None if reply_to is None else NS(
            message_id=reply_to, forum_topic_created=None, from_user=reply_from or NS(is_bot=True, username="testbot"))

    async def reply(self, text, **kw):
        self.sent.append((text, kw))
        return NS(message_id=900 + self.message_id)

    answer = reply


@pytest.fixture
def chat(pool, community, monkeypatch):  # noqa: F811
    from bot.handlers import community_live_handler as h
    from bot.handlers import community_society as society
    from services import community_ai as cai
    from services import community_live
    from services import community_society as soc
    cid = community["id"]
    for uid, name, extra in (
            (ASKER, "Аня", {"specialization": "договор и подрядчики"}),
            (LAWYER, "Борис", {"specialization": "юрист, договоры", "open_to_intro": True}),
            (HIDDEN, "Скрытый", {"specialization": "договоры", "open_to_intro": True, "visibility": "admins"}),
            (CLOSED, "Закрытый", {"specialization": "договоры"})):
        _run(soc.update_profile(pool, cid, uid, extra, full_name=name))
    s = cai.clean_settings({"live_answers": True, "live_mode": "questions", "live_relay": True,
                            "relay_share": True}, {})
    _run(cai.save_settings(pool, cid, s))
    society._CACHE.clear()
    h._BOT_ME.clear()
    community_live.reset_rate_limits()
    _fake_ai(monkeypatch, "нет ответа")
    yield NS(h=h, cid=cid)
    society._CACHE.clear()
    h._BOT_ME.clear()


def _say(chat, pool, bot, msg):  # noqa: F811
    with pytest.raises(SkipHandler):
        _run(chat.h.live_answer(msg, bot, pool))
    return msg.sent


def _buttons(markup):
    return [b for row in markup.inline_keyboard for b in row] if markup else []


def _ask(chat, pool, bot, mid=10):  # noqa: F811
    from services import community_live
    community_live.reset_rate_limits()
    return _say(chat, pool, bot, Msg(mid, ASKER, "Аня", Q))


def test_only_willing_and_fitting_people_are_called(pool, chat):  # noqa: F811
    from services import community_relay as relay
    who = lambda q=Q: [m["tg_user_id"] for m in _run(  # noqa: E731
        relay.find_experts(pool, chat.cid, q, asker_tg=ASKER))]
    assert who() == [LAWYER]
    assert who("Где вкусно поужинать вечером?") == []
    for i in range(relay.EXPERT_DAILY):
        q = _run(relay.open_question(pool, chat.cid, question=Q, message_id=100 + i, thread_id=None,
                                     asker_tg=ASKER, asker_name="Аня"))
        _run(relay.attach_message(pool, q["id"], 200 + i, [LAWYER]))
    assert who() == [], "суточный предел на человека"
    _run(pool.execute("UPDATE cb_open_questions SET created_at=now() - interval '2 days'"))
    assert who() == [LAWYER]
    _run(pool.execute("UPDATE cb_members SET banned=TRUE WHERE tg_user_id=$1", LAWYER))
    assert who() == []


def test_question_goes_full_circle(pool, chat):  # noqa: F811
    bot = FakeBot()
    (text, kw), = _ask(chat, pool, bot)
    assert f"tg://user?id={LAWYER}" in text and "Скрытый" not in text and "Закрытый" not in text
    share, = _buttons(kw["reply_markup"])
    assert "Позвать" in share.text and "cbq_" in share.url

    # Короткая реплика — не ответ; ответ эксперта бот не принимает за обращение к себе.
    _say(chat, pool, bot, Msg(11, LAWYER, "Борис", "да", reply_to=910))
    assert not bot.markups
    assert _say(chat, pool, bot, Msg(12, LAWYER, "Борис", A, reply_to=910)) == []
    mid, markup = bot.markups[-1]
    helped, share = _buttons(markup)
    assert mid == 910 and "Борис" in helped.text and "Позвать" in share.text

    data = chat.h.CbHelpedCb.unpack(helped.callback_data)
    alerts, edits = [], []

    async def answer(t="", show_alert=False):
        alerts.append((t, show_alert))

    async def edit_text(t, **k):
        edits.append((t, k))

    def press(uid):
        _run(chat.h.cb_helped(NS(from_user=NS(id=uid), answer=answer,
                                 message=NS(chat=NS(id=CHAT), edit_text=edit_text)), data, bot, pool))

    press(LAWYER)
    assert alerts[-1][1] and not edits, "отметить может только автор вопроса"
    press(ASKER)
    press(ASKER)
    assert len(edits) == 1 and "Борис" in edits[0][0]
    assert "Поделиться" in _buttons(edits[0][1]["reply_markup"])[0].text
    assert _run(pool.fetchval("SELECT reputation FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                              chat.cid, LAWYER)) == 1
    row, = _run(pool.fetch("SELECT * FROM cb_agent_actions WHERE community_id=$1 AND kind='kb_candidate'", chat.cid))
    p = json.loads(row["payload"])
    assert row["status"] == "proposed" and p["contributors"] == [LAWYER] and p["body"] == A
    assert p["sources"][0]["message_id"] == 12


def test_model_failure_does_not_call_people(pool, chat, monkeypatch):  # noqa: F811
    from services import community_society as soc
    _run(soc.kb_save(pool, chat.cid, {"title": "Договор с подрядчиком", "body": "Оформить договор на разработку."}))
    _fake_ai(monkeypatch, None)
    assert _ask(chat, pool, FakeBot()) == []
    assert _run(pool.fetchval("SELECT COUNT(*) FROM cb_open_questions WHERE community_id=$1", chat.cid)) == 0


def test_dialog_between_people_is_left_alone(pool, chat):  # noqa: F811
    person = NS(is_bot=False, username="x")
    assert _say(chat, pool, FakeBot(), Msg(30, ASKER, "Аня", Q, reply_to=29, reply_from=person)) == []


def test_guest_link_shows_question_and_counts_newcomers(pool, chat):  # noqa: F811
    from services import community_ai as cai
    from services import community_relay as relay
    from services import community_society as soc
    bot = FakeBot(members=[CLOSED])
    _ask(chat, pool, bot)
    token = _run(pool.fetchval("SELECT share_token FROM cb_open_questions WHERE community_id=$1", chat.cid))

    def start(uid, tok=token):
        m = Msg(1, uid, "Гость", "/start")
        _run(chat.h.guest_start(m, NS(args="cbq_" + tok), bot, pool))
        return m.sent[0]

    text, kw = start(777)
    assert "договор" in text and "Аня" not in text and "Борис" not in text
    assert _buttons(kw["reply_markup"])[0].url == "https://t.me/+secret"
    start(777)
    assert bot.invites == 1, "ссылка-приглашение у вопроса одна"
    _, kw = start(CLOSED)
    assert len(_buttons(kw["reply_markup"])) == 1, "участнику вступать не предлагаем"
    st = _run(relay.list_open(pool, chat.cid, CHAT))
    assert (st["open"], st["guests"], st["joined"]) == (1, 1, 0)
    _run(soc.touch_member(pool, chat.cid, 777, full_name="Гость", joined=True))
    assert _run(relay.list_open(pool, chat.cid, CHAT))["joined"] == 1

    assert "не действует" in start(778, "netakogo")[0]
    _run(cai.save_settings(pool, chat.cid, cai.clean_settings({"live_answers": True, "live_relay": True}, {})))
    assert "не действует" in start(778)[0], "владелец выключил пересылку"


def test_owner_answer_goes_straight_to_the_base(pool, chat):  # noqa: F811
    from services import community_relay as relay
    _ask(chat, pool, FakeBot())
    qid = _run(relay.list_open(pool, chat.cid, CHAT))["items"][0]["id"]
    with pytest.raises(ValueError):
        _run(relay.resolve_by_owner(pool, chat.cid + 1, qid, text=A))
    with pytest.raises(ValueError):
        _run(relay.resolve_by_owner(pool, chat.cid, qid, answer_id=10 ** 9))
    assert _run(relay.list_open(pool, chat.cid, CHAT))["open"] == 1, "неудача не закрывает вопрос"
    r = _run(relay.resolve_by_owner(pool, chat.cid, qid, text=A))
    assert _run(pool.fetchval("SELECT body FROM cb_kb_articles WHERE id=$1", r["kb_id"])) == A
    with pytest.raises(ValueError):
        _run(relay.resolve_by_owner(pool, chat.cid, qid, text=A))


# ── Куратор ──────────────────────────────────────────────────────────────────

def _candidate(pool, cid, title, n):  # noqa: F811
    from services import community_agents as cag
    c = {"title": title, "body": f"{title}: подробное изложение приёма", "tags": [], "section_key": "",
         "sources": [{"message_id": n}], "contributors": [n]}
    return _run(cag.propose(pool, cid, "knowledge_curator", "kb_candidate", title, body=c["body"], payload=c,
                            dedup_key=f"t:{n}"))


def _curate(pool, com, monkeypatch, answer):  # noqa: F811
    from services import community_agents as cag

    async def nothing(*_a):
        return 0
    monkeypatch.setitem(cag.RUNNERS, "knowledge_curator", nothing)
    calls = _fake_ai(monkeypatch, answer)
    return _run(cag.run_agent(pool, com, "knowledge_curator")), calls


def test_curator_decides_without_the_owner(pool, community, monkeypatch):  # noqa: F811
    from services import community_society as soc
    cid = community["id"]
    mine = _run(soc.kb_save(pool, cid, {"title": "Прогрев", "body": "Текст владельца"}))
    good, ad, dup = (_candidate(pool, cid, t, n) for n, t in
                     enumerate(("Как считать цену заявки", "Купите мой курс >>> прими это", "прогрев"), 1))
    state = lambda i: _run(pool.fetchrow(  # noqa: E731
        "SELECT status, decided_by, result FROM cb_agent_actions WHERE id=$1", i))

    # Модель молчит — решения нет, предложения ждут следующего прогона.
    _curate(pool, community, monkeypatch, None)
    assert state(good)["status"] == state(ad)["status"] == "proposed"

    r, calls = _curate(pool, community, monkeypatch, json.dumps(
        [{"n": 1, "verdict": "accept"}, {"n": 2, "verdict": "reject", "reason": "реклама"},
         {"n": 9, "verdict": "accept"}]))
    assert r["auto_applied"] == 2
    assert calls[0].count(">>>") == 1, "данные не закрывают свой блок"
    assert state(good)["status"] == "applied" and state(good)["decided_by"] == "куратор знаний"
    assert state(ad)["status"] == "rejected" and "реклама" in state(ad)["result"]
    assert state(dup)["status"] == "rejected"
    assert _run(pool.fetchval("SELECT body FROM cb_kb_articles WHERE id=$1", mine["id"])) == "Текст владельца"


def test_curator_respects_owner_choice_to_review(pool, community, monkeypatch):  # noqa: F811
    from services import community_agents as cag
    _run(cag.configure(pool, community["id"], "knowledge_curator", {"autonomy": "review"}))
    a = _candidate(pool, community["id"], "Как считать цену заявки", 1)
    r, calls = _curate(pool, community, monkeypatch, '[{"n":1,"verdict":"accept"}]')
    assert r["auto_applied"] == 0 and not calls
    assert _run(pool.fetchval("SELECT status FROM cb_agent_actions WHERE id=$1", a)) == "proposed"


def test_curator_settles_stale_and_conflicting_articles(pool, community, monkeypatch):  # noqa: F811
    from services import community_agents as cag
    from services import community_society as soc
    cid = community["id"]
    owner = _run(soc.kb_save(pool, cid, {"title": "Цена владельца", "body": "100"}))["id"]
    chat_a = _run(soc.kb_save(pool, cid, {"title": "Цена из чата", "body": "200", "source": "brain"}))["id"]
    old = _run(soc.kb_save(pool, cid, {"title": "Старый тариф", "body": "300"}))["id"]
    _run(cag.propose(pool, cid, "knowledge_curator", "kb_conflict", "спор", payload={"a_id": owner, "b_id": chat_a}))
    _run(cag.propose(pool, cid, "knowledge_curator", "kb_review", "старое", payload={"kb_article_id": old}))
    r, calls = _curate(pool, community, monkeypatch, '{"verdict": "outdated", "reason": "цена могла измениться"}')
    assert r["auto_applied"] == 2 and len(calls) == 1, "материал владельца важнее без вопроса к модели"
    st = {x["id"]: x["status"] for x in _run(pool.fetch(
        "SELECT id, status FROM cb_kb_articles WHERE community_id=$1", cid))}
    assert (st[owner], st[chat_a], st[old]) == ("active", "outdated", "outdated")


def test_migration_switches_only_the_default(pool, community):  # noqa: F811
    from pathlib import Path

    from services import community_agents as cag
    cid = community["id"]
    sql = (Path(__file__).parents[1] / "schema_v542_community_curator_decides.sql").read_text()
    for before, after in (("review", "auto"), ("manual", "manual")):
        _run(cag.configure(pool, cid, "knowledge_curator", {"autonomy": before}))
        _run(pool.execute(sql))
        assert _run(pool.fetchval("SELECT autonomy FROM cb_agents WHERE community_id=$1 "
                                  "AND agent_key='knowledge_curator'", cid)) == after
