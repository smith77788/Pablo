"""«Проверь перед оплатой» и «Помоги выбрать» (services/pay_check).

Главное здесь — не соврать: честного продавца не запугать, опасное не пропустить,
а непроверенное не выдать за проверенное.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from services import pay_check as pc

NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def _sevs(text):
    return {s for s, _t in pc.read_text(text)["flags"]}


@pytest.mark.parametrize("text", [
    "Пришлите код из СМС, чтобы подтвердить доставку", "Назовите CVV карты", "Гарантированный доход 10% в день",
    "Оплатите по ссылке https://avito-pay.example.com/x", "Доставка https://cdek.oplata-zakaz.ru/1"])
def test_опасное_красное(text):
    assert "red" in _sevs(text)


@pytest.mark.parametrize("text", [
    "Полная предоплата", "Осталось 2 места, успейте", "Оплата в USDT", "Работаем через нашего гаранта",
    "Оплата https://clck.ru/abc", "Перевод на карту Сбера", "Карта 4111 1111 1111 1111"])
def test_сомнительное_жёлтое(text):
    assert _sevs(text) == {"yellow"}


@pytest.mark.parametrize("text", [
    "Торт «Медовик», 1500 ₽. Самовывоз с Ленина 5, можно посмотреть. Доставка СДЭК.",
    "Кроссовки Nike, 42 размер, 5000 руб. Оплата при получении, обмен и возврат 14 дней.",
    "Отправим через https://www.cdek.ru/ru/ и https://www.avito.ru/item", "Телефон 8 900 123 45 67, заказ 1234567812345678",
    "Гарантия 12 месяцев", "Код товара 5512", "Предоплата или оплата при получении, как удобнее"])
def test_честное_объявление_не_пугает(text):
    assert pc.read_text(text)["flags"] == []


def test_имена_в_тексте():
    assert pc.names_in("пишите @Vasya_shop или t.me/vasya_shop, почта a@mail.ru, https://t.me/s/other_ch/5") == ["Vasya_shop", "other_ch"]


# ── Страница канала ──────────────────────────────────────────────────────────

def _page(ids, days, views="1.2K", subs="12.5K", about="Пишите @boss_real"):
    now = datetime.now(timezone.utc)
    return (f'<meta property="og:title" content="Канал"><meta property="og:description" content="{about}">'
            f'<span class="counter_value">{subs}</span> <span class="counter_type">subscribers</span>' + "".join(
                f'<div data-post="shop/{i}"><div class="tgme_widget_message_text js">текст</div>'
                f'<span class="tgme_widget_message_views">{views}</span>'
                f'<time datetime="{(now - timedelta(days=d)).isoformat()}"></time></div>' for i, d in zip(ids, days)))


def _site(monkeypatch, pages):
    from services import sales_source

    async def get(url):
        if url not in pages:
            raise sales_source.SourceError("нет")
        body = pages[url]
        return (body, url) if isinstance(body, str) else body
    monkeypatch.setattr(sales_source, "get", get)


def _check(text, seller):
    return asyncio.run(pc.check(None, text, seller))


def test_старый_живой_канал(monkeypatch):
    _site(monkeypatch, {"https://t.me/s/shop": _page([900, 901, 902, 903, 904], [5, 4, 3, 2, 1]),
                        "https://t.me/s/shop/1": _page([1, 2], [1500, 1499])})
    o = _check("Кроссовки 5000 ₽, пишите @boss_real", {"name": "shop", "who": "Канал"})
    assert pc.level(o) == "green" and any("4 года" in g for g in o["ok"])
    text, _ = pc.report(o, 1)
    assert "ничего не гарантирует" in text and "@shop" in text and "мошенник" not in text.lower()


def test_молодой_накрученный_канал_с_чужим_контактом(monkeypatch):
    _site(monkeypatch, {"https://t.me/s/shop": _page(range(900, 906), [9, 8, 7, 6, 5, 4], views="30"),
                        "https://t.me/s/shop/1": _page([800], [20], views="30")})
    o = _check("Айфон 20000 ₽, писать @other_man", {"name": "shop"})
    said = " ".join(t for _s, t in o["bad"])
    assert "20 дней" in said and "удалили" in said and "накрутку" in said and "@other_man" in said
    assert pc.level(o) == "yellow"


def test_пометка_telegram_красная(monkeypatch):
    page = '<meta property="og:description" content="Warning: Many users reported this account as a scam or a fake.">'
    _site(monkeypatch, {"https://t.me/s/bad_one": (page, "https://t.me/bad_one")})
    assert pc.level(_check("@bad_one", {})) == "red"


def test_непроверенное_так_и_названо(monkeypatch):
    _site(monkeypatch, {})
    o = _check("Торт 1500 ₽", {})
    assert pc.level(o) == "none" and "из сообщения не видно" in o["unseen"]
    o = _check("@nobody_here", {})
    assert pc.level(o) == "none" and "не открылась" in o["unseen"]


def test_новый_и_скрытый_аккаунт():
    bad, good = pc.seller_facts({"born": NOW - timedelta(days=30)}, {}, [], NOW)
    assert "недавно" in bad[0][1] and not good
    bad, good = pc.seller_facts({"born": NOW - timedelta(days=2000)}, {}, [], NOW)
    assert not bad and "5 лет" in good[0]
    assert pc.seller_facts({"hidden": True}, {}, [], NOW)[0]


# ── Ответ и сравнение ────────────────────────────────────────────────────────

def _offer(**kw):
    return {"name": "", "cents": 0, "currency": "RUB", "good": {}, "delivery": False, "bad": [], "ok": [], "unseen": "",
            "seller": "", "who": "", "person": False, "seen": True, **kw}


def test_вопрос_влезает_в_кнопку_и_не_спрашивает_известное():
    assert len(pc.question(_offer())) <= pc.COPY_LIMIT and "отправите" in pc.question(_offer())
    q = pc.question(_offer(good={"later": "", "return": ""}, delivery=True))
    assert "при получении" not in q and "отправите" not in q


def test_чужой_текст_экранирован():
    text, _ = pc.report(_offer(name="<b>взлом", who="<i>x"), 1)
    assert "<b>взлом" not in text and "<i>x" not in text


def test_сравнение_не_советует_опасное_и_называет_причину():
    red, ok = [("red", "x")], {"later": "", "return": ""}
    text = pc.compare([_offer(name="А", cents=100000, bad=red), _offer(name="Б", cents=300000, good=ok), _offer(name="В", cents=310000)])
    assert "номер 2" in text and "условия понятнее" in text and "Номер 1 заметно дешевле" in text
    assert "ни одно" in pc.compare([_offer(bad=red), _offer(bad=red)])
    assert "явного нет" in pc.compare([_offer(), _offer()])


def test_разные_валюты_не_сравниваются_по_цене():
    assert "цена ниже" not in pc.compare([_offer(cents=100, currency="USD"), _offer(cents=5000)])


# ── Бот ──────────────────────────────────────────────────────────────────────

def test_без_просьбы_проверяется_только_чужое_объявление():
    from bot.handlers import pay_check as h

    def msg(text, sender=5):
        return SimpleNamespace(text=text, caption=None, from_user=SimpleNamespace(id=1),
                               forward_origin=SimpleNamespace(sender_user=SimpleNamespace(id=sender)))
    assert h._unasked(msg("Кроссовки 5000 ₽"))
    assert not h._unasked(msg("Кроссовки 5000 ₽", sender=1))
    assert not h._unasked(msg("Привет, как дела?"))


def test_частые_проверки_придержаны():
    from bot.handlers import pay_check as h
    h._seen.clear()
    assert h._wait(77) == "" and "по одному" in h._wait(77)
    h._seen[78] = (0.0, int(__import__("time").time() // 86400), h.PER_DAY)
    assert "завтра" in h._wait(78)
    h._seen.clear()


def test_раздел_продаж_начинается_с_двух_входов():
    from bot.handlers.botmother_menu import _section_kb
    data = [b.callback_data for row in _section_kb("sales").inline_keyboard for b in row]
    assert {"sh:my", "pc:o", "fm:o"} <= set(data)


def test_путь_покупателя_через_диспетчер(monkeypatch):
    """Команда → два пересланных поста → сравнение; болтовня без просьбы не трогается."""
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.base import BaseSession
    from aiogram.types import Message, Update

    from bot.handlers import pay_check as h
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
                                           "text": "x"}, context={"bot": bot})
    _site(monkeypatch, {})
    monkeypatch.setattr(h, "PAUSE_SEC", 0)
    h._seen.clear()
    monkeypatch.setattr(h.router, "_parent_router", None)
    user = {"id": 1, "is_bot": False, "first_name": "П"}

    async def go():
        bot, dp, n = Bot("1:" + "a" * 35, session=Session()), Dispatcher(), iter(range(1, 99))
        dp.include_router(h.router)

        async def msg(text, channel=None):
            m = {"message_id": next(n), "date": 1, "chat": {"id": 1, "type": "private"}, "from": user, "text": text}
            if text.startswith("/"):
                m["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
            if channel:
                m["forward_origin"] = {"type": "channel", "date": 1, "message_id": 5,
                                       "chat": {"id": -1001, "type": "channel", "title": "К", "username": channel}}
            out.clear()
            await dp.feed_update(bot, Update.model_validate({"update_id": next(n), "message": m}))
            return [getattr(x, "text", "") for x in out]
        assert await msg("Привет", channel="any_ch") == []
        assert "Перешлите" in (await msg("/start check"))[0]
        assert "@first_ch" in (await msg("Стол 5000 ₽", channel="first_ch"))[-1]
        await msg("Стол 4000 ₽, доставка", channel="second_ch")
        assert any(b.callback_data == "pc:c" for row in out[-1].reply_markup.inline_keyboard for b in row)
        out.clear()
        await dp.feed_update(bot, Update.model_validate({"update_id": next(n), "callback_query": {
            "id": "1", "from": user, "chat_instance": "1", "data": "pc:c",
            "message": {"message_id": 5, "date": 1, "chat": {"id": 1, "type": "private"}, "text": "x"}}}))
        assert any("Сравнение" in (getattr(x, "text", "") or "") for x in out)
    asyncio.run(go())
    h._seen.clear()


def test_открытая_продавцом_история_говорит_в_его_пользу(monkeypatch):
    """/check и /seller отвечают на один вопрос, поэтому история продаж видна в обоих."""
    from services import seller_check

    async def _profile(_pool, uid):
        return {"done": 12, "buyers": 9, "cancelled": 0, "since": "01.2026"} if uid == 555 else None
    monkeypatch.setattr(seller_check, "profile", _profile)
    ok = asyncio.run(pc.check(object(), "Торт 1500 ₽", {"user_id": 555, "who": "Анна"}))["ok"]
    assert any("заказов: 12" in t and "покупателей: 9" in t for t in ok)
    ok = asyncio.run(pc.check(object(), "Торт 1500 ₽", {"user_id": 556, "who": "Олег"}))["ok"]
    assert not any("историю" in t for t in ok)

    async def _boom(_pool, _uid):
        raise RuntimeError("база недоступна")
    monkeypatch.setattr(seller_check, "profile", _boom)
    assert asyncio.run(pc.check(object(), "Торт 1500 ₽", {"user_id": 555, "who": "Анна"}))
