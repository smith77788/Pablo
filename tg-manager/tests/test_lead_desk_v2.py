"""Вторая версия меню нового пользователя — без базы.

Каждый тест ловит конкретный провал первой версии:
* кнопки шаблонов собирались с «:» в значении, и aiogram отказывался
  собрать клавиатуру — «Написать» падал на открытии ввода;
* «Написать» уводил в личку, а шаблон затирал текст уведомления итогом;
* уведомление ждало живую проверку номера до ~50 секунд;
* сводка о нескольких людях приходила без единой кнопки;
* кнопка без обработчика молча «висит» у владельца.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bot.callbacks import LeadCb
from bot.handlers import lead_actions as actions
from services import bot_event_notify as ben
from services import lead_desk as ld

ROOT = Path(__file__).resolve().parents[1]
LEAD = {"id": 9, "tg_user_id": 77, "username": "lead_user", "first_name": "Лид",
        "source_kind": "start", "source_bot_id": 5, "source_chat_id": 0}


def _actions(markup) -> list[str]:
    out = []
    for row in markup.inline_keyboard:
        for b in row:
            if b.callback_data and b.callback_data.startswith("lead:"):
                out.append(LeadCb.unpack(b.callback_data).action)
    return out


def _cb(chat_type="channel", markup=None):
    msg = SimpleNamespace(chat=SimpleNamespace(id=-100500, type=chat_type), message_id=3,
                          html_text="уведомление", reply_markup=markup,
                          edit_text=AsyncMock(), edit_reply_markup=AsyncMock())
    return SimpleNamespace(from_user=SimpleNamespace(id=123), answer=AsyncMock(), message=msg)


@pytest.mark.asyncio
async def test_template_menu_packs_and_opens_in_place(monkeypatch):
    monkeypatch.setattr(ld, "list_templates", AsyncMock(return_value=[
        {"key": "t15", "title": "Скидка", "body": "x", "custom": True},
        {"key": "d0", "title": "👋 Приветствие", "body": "y", "custom": False}]))
    monkeypatch.setattr(ld, "get_lead", AsyncMock(return_value=LEAD))
    monkeypatch.setattr(ld, "get_manager", AsyncMock(return_value={"account_id": 1,
                                                                   "username": "mgr"}))
    cb = _cb()
    bot = SimpleNamespace(send_message=AsyncMock())
    await actions.cb_lead_write(cb, LeadCb(action="wm", lead=9), bot, object(), object())
    bot.send_message.assert_not_awaited()          # не уводит в личку
    cb.message.edit_text.assert_not_awaited()      # текст уведомления цел
    markup = cb.message.edit_reply_markup.await_args.kwargs["reply_markup"]
    args = [LeadCb.unpack(b.callback_data).arg for row in markup.inline_keyboard
            for b in row if b.callback_data]
    assert "m-t15" in args and "m-d0" in args
    assert {"tpl", "wt", "ta", "back"} <= set(_actions(markup))


@pytest.mark.asyncio
async def test_template_asks_then_sends_without_touching_notification_text(monkeypatch):
    monkeypatch.setattr(ld, "get_lead", AsyncMock(return_value=LEAD))
    monkeypatch.setattr(ld, "get_template", AsyncMock(return_value={
        "key": "d0", "title": "Привет", "body": "Здравствуйте!", "custom": False}))
    cb = _cb()
    await actions.cb_lead_template(cb, LeadCb(action="tpl", lead=9, arg="m-d0"), object())
    assert cb.answer.await_args.args[0] == "Здравствуйте!"   # превью до отправки
    confirm = cb.message.edit_reply_markup.await_args.kwargs["reply_markup"]
    assert _actions(confirm)[0] == "tps"

    deliver = AsyncMock(return_value="✅ Менеджер @mgr отправил сообщение")
    monkeypatch.setattr(actions, "_deliver", deliver)
    monkeypatch.setattr(actions, "_remember_origin", AsyncMock())
    state = SimpleNamespace(storage=object())
    bot = SimpleNamespace(id=1)
    cb2 = _cb()
    await actions.cb_lead_template_send(cb2, LeadCb(action="tps", lead=9, arg="m-d0"),
                                        bot, object(), object(), state)
    assert deliver.await_args.args[5:7] == ("mgr", "Здравствуйте!")
    cb2.message.edit_text.assert_not_awaited()
    assert "crm" in _actions(cb2.message.edit_reply_markup.await_args.kwargs["reply_markup"])


@pytest.mark.asyncio
async def test_notification_does_not_wait_for_phone_check(monkeypatch):
    order = []
    gate = asyncio.Event()

    async def deliver(*a, card=None, sent=None, **kw):
        order.append(("deliver", card))
        sent.append((-100500, 11))
        return True

    async def live_phone(*a, **kw):
        await gate.wait()
        return "+380501112233", "found"

    monkeypatch.setattr(ben._routes, "deliver", deliver)
    monkeypatch.setattr(ld, "live_phone", live_phone)
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    batch = [{"who": "@lead_user", "kind": "new", "ident": {"id": 77, "username": "lead_user"},
              "phone": None, "phone_state": "checking"}]
    await ben._dispatch(None, bot, 123, bot_id=5, event="start", kind="start", batch=batch,
                        lead_id=9, markup=None, rebuild=lambda: ben.start_note("shop", batch),
                        dedup="k")
    assert "проверяю" in order[0][1]               # ушло сразу, номер ещё ищется
    bot.edit_message_text.assert_not_awaited()
    gate.set()
    for _ in range(5):
        await asyncio.sleep(0)
    edit = bot.edit_message_text.await_args
    assert "+380501112233" in edit.args[0] and edit.kwargs["message_id"] == 11


@pytest.mark.asyncio
async def test_batch_summary_has_a_button_per_person(monkeypatch):
    monkeypatch.setattr(ld, "save_batch", AsyncMock(return_value=42))
    batch = [{"lead_id": 1, "ident": {"id": 11, "username": "a"}},
             {"lead_id": 2, "ident": {"id": 12, "first_name": "Бета"}},
             {"lead_id": None, "ident": None}]
    markup = await ben._batch_markup(None, 123, batch)
    picks = [LeadCb.unpack(b.callback_data) for row in markup.inline_keyboard for b in row
             if b.callback_data and LeadCb.unpack(b.callback_data).action == "pick"]
    assert [(p.lead, p.arg) for p in picks] == [(1, "42"), (2, "42")]
    assert [b.text for row in markup.inline_keyboard for b in row][:2] == ["👤 @a", "👤 Бета"]


@pytest.mark.asyncio
async def test_submenus_keep_the_way_back_to_the_summary():
    person = ben.menu_for(LEAD, batch_id=42)
    assert "bl" in _actions(person)
    cb = _cb(markup=person)
    await actions._swap_menu(cb, ben.lead_buttons(9, bot_write=True))
    assert "bl" in _actions(cb.message.edit_reply_markup.await_args.kwargs["reply_markup"])


def test_every_lead_button_has_a_handler():
    src = (ROOT / "bot" / "handlers" / "lead_actions.py").read_text(encoding="utf-8")
    handled = set(re.findall(r'F\.action == "(\w+)"', src))
    for group in re.findall(r"F\.action\.in_\(\{([^}]*)\}\)", src):
        handled |= set(re.findall(r'"(\w+)"', group))
    menus = [ben.lead_buttons(9, bot_write=True, join=(5, -100, 77), username="u",
                              in_chat=True, batch_id=4),
             ben.reply_buttons(LEAD), ben.batch_buttons(4, [(1, "a"), (2, "b")])]
    used = {a for m in menus for a in _actions(m)}
    assert used - handled == set()


def test_reply_markup_is_built_for_listener_owner_card():
    markup = ben.reply_buttons(LEAD)
    assert _actions(markup)[0] == "wm"
    assert any(b.url == "https://t.me/lead_user" for row in markup.inline_keyboard for b in row)
