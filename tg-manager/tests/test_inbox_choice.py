"""Присланное без вопроса — выбор действий, а не догадка (services/inbox_choice).

Прод 29.12.2026: владелец написал боту, а тот ответил «Нужна ссылка на канал или прайс».
Шаг «Магазин за минуту» хранился без срока и забирал любое следующее сообщение.
Теперь брошенный шаг закрывается, а @канал, пересланное и прайс получают кнопки.
"""
from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

from services import inbox_choice as ic

USER = {"id": 1, "is_bot": False, "first_name": "Аня"}
BOT_USER = {"id": 42, "is_bot": True, "first_name": "Бот"}
PRICE = "Торт медовик 1500 ₽\nЭклер 200 ₽\nНаполеон 1300 ₽"


def test_канал_даёт_все_действия_разбор_первым():
    m = ic.from_text("https://t.me/moy_kanal")
    assert m["channel"] == "moy_kanal"
    assert ic.actions(m) == [ic.CHECKUP, ic.REGDATE, ic.SHOP_CHANNEL, ic.PAYCHECK]
    assert "@moy_kanal" in ic.prompt(m)


def test_прайс_и_болтовня():
    assert ic.actions(ic.from_text(PRICE)) == [ic.SHOP_PRICE]
    assert ic.from_text("Привет, как дела?") is None
    assert ic.from_text("Торт 1500") is None          # одна строка — не прайс


def test_пересланное_объявление_ставит_проверку_первой():
    ent = {"id": -1001, "type": "channel", "name": "К", "username": "shop_ch"}
    m = ic.from_forward("Стол 5000 ₽", ent, {"name": "shop_ch"}, offer=True)
    assert ic.actions(m) == [ic.PAYCHECK, ic.CHECKUP, ic.REGDATE, ic.SHOP_CHANNEL]
    hidden = ic.from_forward("привет", None, {"hidden": True}, offer=False)
    assert ic.actions(hidden) == [ic.PAYCHECK]


def test_шаг_без_отметки_устарел():
    from bot.utils import fresh_step
    assert not fresh_step.is_fresh({})
    assert fresh_step.is_fresh({fresh_step.KEY: time.time()})
    assert not fresh_step.is_fresh({fresh_step.KEY: time.time() - fresh_step.STEP_TTL - 1})


def _harness(monkeypatch):
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.base import BaseSession
    from aiogram.types import Message
    from bot.handlers import channel_checkup, inbox_choice, pay_check, sales_shop
    out: list = []

    class Session(BaseSession):
        async def close(self):
            return None

        async def stream_content(self, *_a, **_k):
            yield b""

        async def make_request(self, bot, method, timeout=None):
            out.append(method)
            if method.__returning__ is bool:
                return True
            return Message.model_validate({"message_id": 900 + len(out), "date": 0, "chat": {"id": 1, "type": "private"},
                                           "from": BOT_USER, "text": "x"}, context={"bot": bot})

    routers = (sales_shop.router, inbox_choice.router, pay_check.router, channel_checkup.router)
    for r in routers:
        monkeypatch.setattr(r, "_parent_router", None)
    bot, dp = Bot("1:" + "a" * 35, session=Session()), Dispatcher(pool=None)
    for r in routers:
        dp.include_router(r)
    return bot, dp, out


def _feed(bot, dp, out, n, *, text=None, forward=None, data=None, cb_message_id=900):
    from aiogram.types import Update
    out.clear()
    if data is not None:
        upd = {"update_id": next(n), "callback_query": {
            "id": str(next(n)), "from": USER, "chat_instance": "1", "data": data,
            "message": {"message_id": cb_message_id, "date": 1, "chat": {"id": 1, "type": "private"},
                        "from": BOT_USER, "text": "x"}}}
    else:
        m = {"message_id": next(n), "date": 1, "chat": {"id": 1, "type": "private"}, "from": USER, "text": text}
        if text and text.startswith("/"):
            m["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        if forward:
            m["forward_origin"] = {"type": "channel", "date": 1, "message_id": 5,
                                   "chat": {"id": -1001, "type": "channel", "title": "К", "username": forward}}
        upd = {"update_id": next(n), "message": m}
    return dp.feed_update(bot, Update.model_validate(upd))


def _buttons(method) -> dict:
    kb = getattr(method, "reply_markup", None)
    return {b.text: b.callback_data for row in (kb.inline_keyboard if kb else []) for b in row}


async def _state(dp, bot):
    from aiogram.fsm.storage.base import StorageKey
    key = StorageKey(bot_id=bot.id, chat_id=1, user_id=1)
    return await dp.storage.get_state(key), await dp.storage.get_data(key)


def test_брошенный_шаг_магазина_не_забирает_канал(monkeypatch):
    """Регресс прода: шаг магазина без срока отвечал «Нужна ссылка на канал или прайс»."""
    from aiogram.fsm.storage.base import StorageKey
    from bot.handlers import sales_shop
    bot, dp, out = _harness(monkeypatch)
    from_channel = AsyncMock()
    monkeypatch.setattr(sales_shop.shop_svc, "from_channel", from_channel)
    n = iter(range(1, 999))

    async def go():
        key = StorageKey(bot_id=bot.id, chat_id=1, user_id=1)
        await dp.storage.set_state(key, sales_shop.ShopFSM.source.state)   # шаг остался с прошлой недели
        await _feed(bot, dp, out, n, text="@moy_kanal")
        assert not from_channel.await_count
        assert out and out[-1].text == "Что сделать с каналом @moy_kanal?"
        assert set(_buttons(out[-1])) == {*(ic.LABELS[a] for a in ic.actions(ic.from_text("@moy_kanal"))),
                                           "✖️ Ничего не делать"}
        assert (await _state(dp, bot))[0] is None
    asyncio.run(go())


def test_нажатый_магазин_берёт_канал_сразу(monkeypatch):
    from bot.handlers import sales_shop
    bot, dp, out = _harness(monkeypatch)
    from_channel = AsyncMock(return_value={"token": "t"})
    monkeypatch.setattr(sales_shop.shop_svc, "from_channel", from_channel)
    monkeypatch.setattr(sales_shop, "_ready", AsyncMock())
    n = iter(range(1, 999))

    async def go():
        await _feed(bot, dp, out, n, text="/shop")
        assert "Магазин за минуту" in out[-1].text
        await _feed(bot, dp, out, n, text="@moy_kanal")
        assert from_channel.await_args.args[1:] == (1, "moy_kanal")
        sales_shop._ready.assert_awaited_once()
    asyncio.run(go())


def test_выбор_по_каналу_выполняет_прежние_действия(monkeypatch):
    from bot.handlers import channel_checkup, reg_checker, sales_shop
    bot, dp, out = _harness(monkeypatch)
    from_channel = AsyncMock(return_value={"token": "t"})
    monkeypatch.setattr(sales_shop.shop_svc, "from_channel", from_channel)
    monkeypatch.setattr(sales_shop, "_ready", AsyncMock())
    run_checkup = AsyncMock()
    monkeypatch.setattr(channel_checkup, "_run", run_checkup)
    regdate = AsyncMock()
    monkeypatch.setattr(reg_checker, "_handle_text_entity", regdate)
    n = iter(range(1, 999))

    async def go():
        await _feed(bot, dp, out, n, text="t.me/moy_kanal")
        assert not run_checkup.await_count            # сам больше не решает
        buttons = _buttons(out[-1])
        await _feed(bot, dp, out, n, data=buttons[ic.LABELS[ic.SHOP_CHANNEL]])
        assert from_channel.await_args.args[1:] == (1, "moy_kanal")
        await _feed(bot, dp, out, n, data=buttons[ic.LABELS[ic.REGDATE]])
        msg = regdate.await_args.args[0]
        assert msg.from_user.id == 1 and regdate.await_args.args[3] == "@moy_kanal"
        await _feed(bot, dp, out, n, data=buttons[ic.LABELS[ic.CHECKUP]])   # меню живо и после других действий
        assert run_checkup.await_args.args[1:3] == (1, "@moy_kanal")
        await _feed(bot, dp, out, n, data="ib:ck:00000000")
        assert out and getattr(out[-1], "show_alert", False)
    asyncio.run(go())


def test_пересланное_объявление_проверяется_по_выбору(monkeypatch):
    from bot.handlers import pay_check
    from services import pay_check as pc
    bot, dp, out = _harness(monkeypatch)
    monkeypatch.setattr(pay_check, "PAUSE_SEC", 0)
    pay_check._seen.clear()
    check = AsyncMock(return_value={"ok": [], "warn": [], "ask": [], "seller": {}, "cents": 0})
    monkeypatch.setattr(pc, "check", check)
    monkeypatch.setattr(pc, "report", lambda offer, n: ("отчёт", []))
    n = iter(range(1, 999))

    async def go():
        await _feed(bot, dp, out, n, text="Стол 5000 ₽", forward="shop_ch")
        assert not check.await_count
        buttons = _buttons(out[-1])
        assert list(buttons)[0] == ic.LABELS[ic.PAYCHECK]
        await _feed(bot, dp, out, n, data=buttons[ic.LABELS[ic.PAYCHECK]])
        assert check.await_args.args[1] == "Стол 5000 ₽" and check.await_args.args[2]["name"] == "shop_ch"
    asyncio.run(go())
    pay_check._seen.clear()


def test_прайс_открывает_магазин_по_выбору_а_болтовня_молчит(monkeypatch):
    from bot.handlers import sales_shop
    bot, dp, out = _harness(monkeypatch)
    from_text = AsyncMock(return_value={"token": "t"})
    monkeypatch.setattr(sales_shop.shop_svc, "from_text", from_text)
    monkeypatch.setattr(sales_shop, "_ready", AsyncMock())
    n = iter(range(1, 999))

    async def go():
        await _feed(bot, dp, out, n, text="Привет, как дела?")
        assert out == []
        await _feed(bot, dp, out, n, text=PRICE)
        await _feed(bot, dp, out, n, data=_buttons(out[-1])[ic.LABELS[ic.SHOP_PRICE]])
        assert from_text.await_args.args[1:3] == (1, PRICE)
    asyncio.run(go())


def test_разбор_по_кнопке_берёт_канал_сразу(monkeypatch):
    from bot.callbacks import CheckupCb
    from bot.handlers import channel_checkup
    bot, dp, out = _harness(monkeypatch)
    run_checkup = AsyncMock()
    monkeypatch.setattr(channel_checkup, "_run", run_checkup)
    n = iter(range(1, 999))

    async def go():
        await _feed(bot, dp, out, n, data=CheckupCb(action="ask").pack())
        await _feed(bot, dp, out, n, text="Привет")
        assert "Нужно @имя" in out[-1].text and not run_checkup.await_count
        await _feed(bot, dp, out, n, text="@moy_kanal")
        assert run_checkup.await_args.args[1:3] == (1, "@moy_kanal")
        assert (await _state(dp, bot))[0] is None
    asyncio.run(go())
