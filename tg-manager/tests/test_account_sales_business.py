"""Менеджер продаж на аккаунте флота через бизнес-бота Infragram.

Регресс 23.12.2026: бот Infragram подключён к аккаунтам флота как «чат-бот»
Telegram Business (#941/#943), но business_message по такому подключению
Хранилище молча отбрасывало (подключение флота — не Хранилище), и до менеджера
продаж сообщения клиентов не доходили вовсе. Теперь апдейт уходит менеджеру
аккаунта, ответ — sendMessage с business_connection_id от имени аккаунта.
Ещё здесь: путь слушателя уступает личку бизнес-боту (без двойных ответов) и
экран говорит словами, как до менеджера доходят сообщения.
"""
from __future__ import annotations

import asyncio
import os
import types

import pytest

from services import account_sales as acs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONN = "conn-fleet-1"
ACC_TG = 555000
PERSONA = {"id": 7, "owner_id": 11, "account_id": 5, "is_active": True,
           "account_all_dms": True, "account_skip_contacts": True, "account_chats": [],
           "_business": {"connection_id": CONN}}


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


class FakeBot:
    def __init__(self, fail=None):
        self.sent, self.actions, self.fail = [], [], fail

    async def send_chat_action(self, chat_id, action, business_connection_id=None):
        self.actions.append((chat_id, action, business_connection_id))

    async def send_message(self, chat_id, text, business_connection_id=None, **kw):
        if self.fail:
            raise self.fail
        self.sent.append((chat_id, text, business_connection_id))


def _msg(text="Сколько стоит?", *, sender_id=100, by_bot=False, is_bot=False, conn=CONN):
    return types.SimpleNamespace(
        business_connection_id=conn, text=text,
        chat=types.SimpleNamespace(id=sender_id if sender_id != ACC_TG else 100, type="private"),
        from_user=types.SimpleNamespace(id=sender_id, username="client", first_name="Оля",
                                        last_name=None, is_bot=is_bot),
        sender_business_bot=types.SimpleNamespace(id=1) if by_bot else None)


@pytest.fixture
def wired(monkeypatch):
    from services import bot_sales_persona as bsp, infra_memory
    state = {"acc": {"account_id": 5, "owner_id": 11, "tg_user_id": ACC_TG,
                     "status": "connected", "can_reply": True},
             "contact": False, "calls": [], "took_over": [], "persona": dict(PERSONA)}

    async def business_account(pool, conn):
        return dict(state["acc"]) if conn == CONN else None
    monkeypatch.setattr(acs, "business_account", business_account)

    async def persona_for_account(pool, account_id, *, fresh=False):
        return dict(state["persona"]) if state["persona"] else None
    monkeypatch.setattr(acs, "persona_for_account", persona_for_account)

    async def is_account_contact(pool, account_id, user_id):
        return state["contact"]
    monkeypatch.setattr(acs, "is_account_contact", is_account_contact)

    async def took_over(pool, owner_id, account_id, customer):
        state["took_over"].append((owner_id, account_id, customer))
    monkeypatch.setattr(acs, "_mark_human_took_over", took_over)

    async def handle_incoming(pool, bot_id, owner_id, chat_id, text, **kw):
        state["calls"].append((bot_id, owner_id, chat_id, text))
        return {"reply": "300 ₽", "handoff": False, "silent": False}
    monkeypatch.setattr(bsp, "handle_incoming", handle_incoming)
    monkeypatch.setattr(bsp, "typing_delay", lambda chunk: 0)

    async def quarantined(pool, account_id, **kw):
        return False
    monkeypatch.setattr(infra_memory, "is_account_quarantined", quarantined)

    async def note_outcome(*a, **k):
        return None
    monkeypatch.setattr(acs, "note_outcome", note_outcome)
    return state


def _deliver(bot, message):
    async def body():
        handled = await acs.on_business_message(None, bot, message)
        for t in list(acs._tasks):
            await t
        return handled
    return _run(body())


def test_сообщение_клиента_аккаунту_флота_доходит_до_менеджера(wired):
    bot = FakeBot()
    assert _deliver(bot, _msg()) is True, "подключение флота — не Хранилище"
    assert wired["calls"] == [(-5, 11, 100, "Сколько стоит?")]
    assert bot.sent == [(100, "300 ₽", CONN)], "ответ от имени аккаунта через бизнес-бота"
    assert bot.actions == [(100, "typing", CONN)]


def test_чужое_подключение_идёт_в_хранилище(wired):
    bot = FakeBot()
    assert _deliver(bot, _msg(conn="vault-conn")) is False
    assert wired["calls"] == [] and bot.sent == []


def test_свой_ответ_бота_не_будит_менеджера(wired):
    bot = FakeBot()
    assert _deliver(bot, _msg(sender_id=ACC_TG, by_bot=True))
    assert wired["calls"] == [] and wired["took_over"] == []


def test_владелец_ответил_с_аккаунта_сам(wired):
    bot = FakeBot()
    assert _deliver(bot, _msg(sender_id=ACC_TG, text="Здравствуйте, это я"))
    assert wired["took_over"] == [(11, 5, 100)]
    assert wired["calls"] == []


def test_контакт_аккаунта_и_боты_без_ответа(wired):
    bot = FakeBot()
    wired["contact"] = True
    _deliver(bot, _msg())
    wired["contact"] = False
    _deliver(bot, _msg(is_bot=True))
    assert wired["calls"] == [] and bot.sent == []


def test_без_права_отвечать_или_без_менеджера_молчит(wired):
    bot = FakeBot()
    wired["acc"]["can_reply"] = False
    assert _deliver(bot, _msg())
    wired["acc"]["can_reply"] = True
    wired["persona"] = None
    assert _deliver(bot, _msg())
    assert wired["calls"] == [] and bot.sent == []


def test_пауза_telegram_у_бизнес_бота(wired):
    class TelegramRetryAfter(Exception):
        retry_after = 30
    bot = FakeBot(fail=TelegramRetryAfter("Flood control exceeded"))
    _deliver(bot, _msg())
    assert acs.paused_for(5) > 20
    bot2 = FakeBot()
    _deliver(bot2, _msg("ещё вопрос"))
    assert bot2.sent == [], "до конца паузы менеджер молчит"


def test_слушатель_уступает_личку_бизнес_боту(monkeypatch):
    async def persona_for_account(pool, account_id, *, fresh=False):
        return dict(PERSONA)
    monkeypatch.setattr(acs, "persona_for_account", persona_for_account)
    ev = types.SimpleNamespace(
        message=types.SimpleNamespace(message="привет", id=1, mentioned=False),
        is_private=True, is_group=False, chat_id=100, sender_id=100)
    assert _run(acs.on_incoming(None, None, 11, 5, ev)) is False, "иначе два ответа"
    out = types.SimpleNamespace(is_private=True, chat_id=100)
    assert _run(acs.on_outgoing(None, 11, 5, out)) is False, \
        "ответ бизнес-бота слушатель видит исходящим с аккаунта — это не владелец"


def test_экран_говорит_как_доходят_сообщения():
    both = acs.status_lines({"business_status": "connected", "business_can_reply": True,
                             "business_linked": True, "listener_state": "waiting",
                             "listener_reason": "занят операцией #9", "listener_enabled": True})
    assert both[0].startswith("✅ Личные сообщения") and "занят операцией #9" in both[1]
    premium = acs.status_lines({"business_status": "no_premium", "listener_state": None,
                                "listener_enabled": True})
    assert "Нужен Telegram Premium" in premium[0]
    assert "ещё не подключался" in premium[1]
    assert acs.status_lines({}) == []
    js = _read("mini_app/screens/sales_manager.js")
    assert "status_lines" in js and "spAccState" in js


def test_роутер_флота_стоит_перед_хранилищем():
    main = _read("main.py")
    assert main.index("include_router(fleet_business_handler.router)") < \
        main.index("include_router(business_vault_handler.router)")
    src = _read("bot/handlers/fleet_business.py")
    assert "account_sales.on_business_message" in src and "SkipHandler" in src


def test_роутер_флота_отдаёт_чужое_хранилищу(monkeypatch):
    from aiogram.dispatcher.event.bases import SkipHandler
    from bot.handlers import fleet_business

    seen = []

    async def on_business_message(pool, bot, message):
        seen.append(message)
        return message == "fleet"
    monkeypatch.setattr(acs, "on_business_message", on_business_message)
    assert _run(fleet_business.on_fleet_business_message("fleet", None, None)) is None
    with pytest.raises(SkipHandler):
        _run(fleet_business.on_fleet_business_message("vault", None, None))
    assert seen == ["fleet", "vault"]
