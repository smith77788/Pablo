"""Менеджер продаж на подключённом аккаунте (services/account_sales.py).

Раньше персону продавца можно было назначить только боту, и подключённый к
Infragram аккаунт клиентам не отвечал вовсе. Здесь — где менеджер аккаунта
отвечает и где молчит, как уходит ответ (тем же клиентом слушателя, с
«печатает…», с потолком в час и паузой на FloodWait), и что владелец, ответив
клиенту сам, забирает диалог.
"""
from __future__ import annotations

import asyncio
import os
import types

import pytest

from services import account_sales as acs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture(autouse=True)
def _clean_state():
    acs._reset_for_tests()
    yield
    acs._reset_for_tests()


PERSONA = {"id": 7, "owner_id": 11, "account_id": 5, "is_active": True,
           "account_all_dms": True, "account_skip_contacts": True, "account_chats": []}


def _ask(persona=None, **kw):
    base = dict(is_private=True, is_group=False, chat_id=100, chat_username=None,
                sender_id=100, sender_username="client", sender_is_bot=False,
                sender_is_contact=False, sender_is_self=False, mentioned=False)
    base.update(kw)
    return acs.should_answer(PERSONA if persona is None else persona, **base)


# ── Разбор выбранных чатов ───────────────────────────────────────────────────

def test_чаты_из_формы_приводятся_к_одной_форме():
    got = acs.parse_chat_refs(
        "@Shop_Group\nhttps://t.me/MyChannelChat, t.me/c/1234567/89 -1001234567 42 @shop_group")
    assert got == ["shop_group", "mychannelchat", "-1001234567", "42"]
    assert acs.parse_chat_refs(["@abcd_e", " ", "777"]) == ["abcd_e", "777"]
    assert acs.parse_chat_refs(None) == []


@pytest.mark.parametrize("bad", ["t.me/+AbCdEf", "https://t.me/joinchat/xyz", "@ab", "чат продаж"])
def test_непонятный_чат_отбивается_по_русски(bad):
    with pytest.raises(ValueError) as e:
        acs.parse_chat_refs(bad)
    assert any(ch in str(e.value) for ch in "абвгдеёжзиклмнопрстуфхцчшщыэюя")


def test_ключ_диалогов_аккаунта_не_пересекается_с_ботами():
    assert acs.account_key(5) == -5 and acs.account_key(-5) == -5
    assert acs.is_account_key(-5) and not acs.is_account_key(123456)


# ── Где отвечает ─────────────────────────────────────────────────────────────

def test_личные_сообщения_отвечает():
    assert _ask() == (True, "личный чат")


def test_молчит_контактам_ботам_служебным_и_себе():
    assert not _ask(sender_is_contact=True)[0], "знакомые не должны попасть на продавца"
    assert not _ask(sender_is_bot=True)[0]
    assert not _ask(sender_id=777000, chat_id=777000)[0], "коды входа Telegram"
    assert not _ask(sender_is_self=True)[0]


def test_контакт_из_списка_чатов_получает_ответ():
    p = dict(PERSONA, account_chats=["client"])
    assert _ask(p, sender_is_contact=True)[0]


def test_только_выбранные_личные_чаты():
    p = dict(PERSONA, account_all_dms=False, account_chats=["100"])
    assert _ask(p)[0]
    assert not _ask(p, sender_id=200, chat_id=200, sender_username="other")[0]


def test_группа_только_выбранная_и_только_при_обращении():
    p = dict(PERSONA, account_chats=["-1001234567"])
    grp = dict(is_private=False, is_group=True, chat_id=-1001234567, sender_id=300)
    assert not _ask(p, **grp, mentioned=False)[0], "в группе не влезает в каждую реплику"
    assert _ask(p, **grp, mentioned=True)[0]
    # тот же чат, вписанный без -100 и по имени
    assert _ask(dict(PERSONA, account_chats=["1234567"]), **grp, mentioned=True)[0]
    assert _ask(dict(PERSONA, account_chats=["shopchat"]), **dict(grp, chat_username="ShopChat"),
                mentioned=True)[0]
    assert not _ask(PERSONA, **grp, mentioned=True)[0], "невыбранная группа"
    assert not _ask(p, is_private=False, is_group=False, chat_id=-1001234567,
                    mentioned=True)[0], "канал-витрина"


def test_без_активной_персоны_молчит():
    assert not _ask(dict(PERSONA, is_active=False))[0]
    assert not _ask(dict(PERSONA, account_id=None))[0]


# ── Доставка ответа ──────────────────────────────────────────────────────────

class _Action:
    def __init__(self, log):
        self.log = log

    async def __aenter__(self):
        self.log.append("typing")

    async def __aexit__(self, *a):
        return False


class FakeClient:
    def __init__(self, fail=None):
        self.sent, self.log, self.fail = [], [], fail

    def action(self, peer, kind):
        return _Action(self.log)

    async def send_read_acknowledge(self, peer, max_id=0):
        self.log.append(("read", max_id))

    async def send_message(self, peer, text, reply_to=None):
        if self.fail:
            raise self.fail
        self.sent.append((peer, text, reply_to))
        return types.SimpleNamespace(id=len(self.sent))


class FakeEvent:
    def __init__(self, *, text="Сколько стоит доставка?", private=True, group=False,
                 chat_id=100, sender_id=100, mentioned=False, sender=None):
        self.message = types.SimpleNamespace(message=text, id=55, mentioned=mentioned)
        self.is_private, self.is_group = private, group
        self.chat_id, self.sender_id, self.mentioned = chat_id, sender_id, mentioned
        self._sender = sender or types.SimpleNamespace(
            id=sender_id, username="client", first_name="Оля", last_name=None,
            bot=False, contact=False, is_self=False)

    async def get_sender(self):
        return self._sender

    async def get_chat(self):
        return types.SimpleNamespace(username=None)

    async def get_input_chat(self):
        return f"peer:{self.chat_id}"


@pytest.fixture
def wired(monkeypatch):
    """Ход продавца, слушатель, карантин и пульс флуда — подменены."""
    from services import audience_listener, bot_sales_persona as bsp, flood_engine, infra_memory

    state = {"client": FakeClient(), "quarantined": False, "calls": [], "floods": [],
             "reply": {"reply": "Доставка 300 ₽", "handoff": False, "silent": False}}

    async def persona_for_account(pool, account_id, *, fresh=False):
        return dict(PERSONA)
    monkeypatch.setattr(acs, "persona_for_account", persona_for_account)
    monkeypatch.setattr(audience_listener, "client_for", lambda a: state["client"])

    async def quarantined(pool, account_id, **kw):
        return state["quarantined"]
    monkeypatch.setattr(infra_memory, "is_account_quarantined", quarantined)

    async def handle_incoming(pool, bot_id, owner_id, chat_id, text, **kw):
        state["calls"].append((bot_id, owner_id, chat_id, text, kw.get("persona", {}).get("id")))
        return dict(state["reply"])
    monkeypatch.setattr(bsp, "handle_incoming", handle_incoming)
    monkeypatch.setattr(bsp, "typing_delay", lambda chunk: 0)

    async def note_flood(pool, account_id, exc, action_type="default"):
        state["floods"].append((account_id, action_type))
        return getattr(exc, "seconds", 0) or 0
    monkeypatch.setattr(flood_engine, "note_flood", note_flood)
    return state


def test_ответ_уходит_клиентом_слушателя_с_печатает(wired):
    res = _run(acs.answer(None, None, 11, 5, FakeEvent(), FakeEvent()._sender,
                          "Сколько стоит доставка?", is_private=True))
    assert res["reply"] == "Доставка 300 ₽"
    assert wired["calls"] == [(-5, 11, 100, "Сколько стоит доставка?", 7)], \
        "диалог аккаунта — под ключом -account_id, персона — аккаунта"
    assert wired["client"].sent == [("peer:100", "Доставка 300 ₽", None)]
    assert wired["client"].log[0] == ("read", 55) and "typing" in wired["client"].log
    assert acs.is_our_echo(5, 100), "своё сообщение не считается ответом владельца"


def test_в_группе_ответ_цитирует_вопрос(wired):
    ev = FakeEvent(private=False, group=True, chat_id=-1001, sender_id=300, mentioned=True)
    _run(acs.answer(None, None, 11, 5, ev, ev._sender, "цена?", is_private=False))
    assert wired["client"].sent == [("peer:-1001", "Доставка 300 ₽", 55)]
    assert wired["calls"][0][2] == 300, "клиент — человек, а не группа"


def test_без_живого_клиента_слушателя_не_отвечает(wired, monkeypatch):
    from services import audience_listener
    monkeypatch.setattr(audience_listener, "client_for", lambda a: None)
    assert _run(acs.answer(None, None, 11, 5, FakeEvent(), None, "привет", is_private=True)) is None
    assert wired["calls"] == [], "второе подключение той же сессии убивает ключ"


def test_карантин_молчит(wired):
    wired["quarantined"] = True
    assert _run(acs.answer(None, None, 11, 5, FakeEvent(), None, "привет", is_private=True)) is None
    assert wired["calls"] == []


def test_потолок_ответов_в_час(wired, monkeypatch):
    monkeypatch.setattr(acs, "REPLIES_PER_HOUR", 2)
    for _ in range(3):
        _run(acs.answer(None, None, 11, 5, FakeEvent(), None, "привет", is_private=True))
    assert len(wired["client"].sent) == 2
    assert len(wired["calls"]) == 2, "сверх потолка модель даже не зовём"


def test_floodwait_ставит_паузу_и_пишет_пульс(wired):
    class FloodWaitError(Exception):
        seconds = 120
    wired["client"] = FakeClient(fail=FloodWaitError("A wait of 120 seconds is required"))
    _run(acs.answer(None, None, 11, 5, FakeEvent(), None, "привет", is_private=True))
    assert wired["floods"] == [(5, "sales_reply")]
    assert acs.paused_for(5) > 100
    wired["client"] = FakeClient()
    _run(acs.answer(None, None, 11, 5, FakeEvent(), None, "ещё", is_private=True))
    assert wired["client"].sent == [], "до конца паузы менеджер молчит"


def test_peer_flood_пауза_час(wired):
    class PeerFloodError(Exception):
        pass
    wired["client"] = FakeClient(fail=PeerFloodError("PEER_FLOOD"))
    _run(acs.answer(None, None, 11, 5, FakeEvent(), None, "привет", is_private=True))
    assert acs.paused_for(5) > 3000


def test_диалог_у_человека_менеджер_молчит(wired):
    wired["reply"] = {"reply": None, "silent": True, "handoff": True}
    _run(acs.answer(None, None, 11, 5, FakeEvent(), None, "алло", is_private=True))
    assert wired["client"].sent == []


def test_on_incoming_ставит_ответ_только_когда_можно(wired):
    async def body():
        ok = await acs.on_incoming(None, None, 11, 5, FakeEvent())
        await asyncio.sleep(0)
        for t in list(acs._tasks):
            await t
        bot_ev = FakeEvent(sender=types.SimpleNamespace(id=9, username="x_bot", bot=True,
                                                        contact=False, is_self=False))
        no = await acs.on_incoming(None, None, 11, 5, bot_ev)
        other_owner = await acs.on_incoming(None, None, 999, 5, FakeEvent())
        empty = await acs.on_incoming(None, None, 11, 5, FakeEvent(text=""))
        return ok, no, other_owner, empty
    ok, no, other_owner, empty = _run(body())
    assert ok and not no and not other_owner and not empty
    assert len(wired["client"].sent) == 1


# ── Владелец ответил сам ─────────────────────────────────────────────────────

class _Pool:
    def __init__(self):
        self.sql = []

    async def execute(self, q, *a):
        self.sql.append((q, a))
        return "INSERT 0 1"


def test_ответ_владельца_с_аккаунта_забирает_диалог(monkeypatch):
    async def persona_for_account(pool, account_id, *, fresh=False):
        return dict(PERSONA)
    monkeypatch.setattr(acs, "persona_for_account", persona_for_account)
    pool = _Pool()
    ev = types.SimpleNamespace(is_private=True, chat_id=100)
    assert _run(acs.on_outgoing(pool, 11, 5, ev))
    q, args = pool.sql[0]
    assert "handed_off" in q and args[:3] == (-5, 100, 11)

    acs._note_sent(5, 200)
    pool2 = _Pool()
    assert not _run(acs.on_outgoing(pool2, 11, 5, types.SimpleNamespace(is_private=True, chat_id=200)))
    assert pool2.sql == [], "своё сообщение менеджера — не ответ владельца"


# ── Проводка ─────────────────────────────────────────────────────────────────

def test_слушатель_зовёт_менеджера_и_ловит_исходящие():
    src = _read("services/audience_listener.py")
    assert src.count("account_sales.on_incoming") == 2, "ЛС и выбранные группы"
    assert "events.NewMessage(outgoing=True)" in src
    assert "account_sales.on_outgoing" in src


def test_дожим_и_напоминания_не_пишут_первыми_с_аккаунта():
    """Сам менеджер аккаунта первым не пишет: фоновые дожимы берут только
    диалоги ботов (соединение с managed_bots), а ключ аккаунта отрицательный."""
    src = _read("services/bot_sales_persona.py")
    i = src.index("async def list_followup_due")
    assert "JOIN managed_bots" in src[i:i + 1500]
    # Повторные продажи берут точки из sales_points: там боты и магазины Infragram
    # (ключи положительные), а менеджера аккаунта с отрицательным ключом нет.
    from services import sales_points
    assert "JOIN {sales_points.SQL} mb ON mb.bot_id = o.bot_id" in _read("services/sales_repeat.py")
    assert "FROM managed_bots" in sales_points.SQL and "account" not in sales_points.SQL
    assert sales_points.shop_key(1) > 0


def test_экран_назначает_менеджера_аккаунту():
    js = _read("mini_app/screens/sales_manager.js")
    assert "spAcc" in js and "account_chats" in js
    assert "'/targets'" in js     # боты и аккаунты одним списком (persona_targets)
    py = _read("services/persona_targets.py")
    assert "assign_to_account" in py and "unassign_from_account" in py
