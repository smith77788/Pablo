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
