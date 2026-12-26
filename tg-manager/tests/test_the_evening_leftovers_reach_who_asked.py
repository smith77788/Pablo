"""Вечерняя распродажа: остатки уходят тем, кто сам их искал (изобретение №13).

К вечеру у продавца скоропортящегося остаётся товар под списание, а скидку
некому увидеть. Сеть знает, кто сегодня искал это и не нашёл, — предложение
уходит ровно им. Здесь стерегутся границы, без которых это стало бы рассылкой:

  * пишем только тем, у кого ЖИВОЕ поручение под этот товар;
  * один человек — одно предложение по товару в сутки;
  * скидка никогда не выше потолка, который владелец задал себе сам;
  * нет потолка — нет и распродажи: цену назначаем не мы;
  * поручение от предложения не закрывается: человек ничего не обещал;
  * до назначенного часа не пишем вовсе.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
from datetime import datetime, timezone

import pytest

from services import evening_sale as es

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_812_777
BOT_ID = 7_812_900
BUYER = 7_812_001
STRANGER = 7_812_002
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_скидка_растёт_к_ночи_и_не_выше_потолка():
    assert es.percent_at(18, 19, 30) == 0, "до назначенного часа скидки нет"
    assert es.percent_at(19, 19, 30) == es.MIN_PERCENT
    assert es.percent_at(23, 19, 30) == 30
    assert es.percent_at(21, 19, 30) <= 30
    assert es.percent_at(23, 19, 0) == 0, "без потолка владельца распродажи нет"
    assert es.percent_at(23, 19, 3) == 3, "маленький потолок — он и есть предел"
    for hour in range(19, 24):
        assert es.percent_at(hour, 19, 30) <= 30


def test_цена_считается_от_потолка():
    assert es.price_with(30, 10000) == 7000
    assert es.price_with(0, 10000) == 10000
    assert es.price_with(120, 10000) == 0 or es.price_with(120, 10000) >= 0


def test_предложение_не_выдаёт_себя_за_заказ():
    text = es.offer_text({"name": "<b>Хлеб</b>", "price_cents": 10000, "currency": "UAH",
                          "shop": "Пекарня", "bot_username": "bake_bot", "id": 3}, 30)
    assert "<b>Хлеб</b>" not in text, "имя товара обязано экранироваться"
    assert "решение за вами" in text.lower()
    assert "поручение остаётся в силе" in text.lower(), (
        "предложение не должно выглядеть как закрытие поручения")
    assert es.offer_buttons({"bot_username": "", "id": 3}) == []


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '_resilient("evening_sale"' in main, "вечерний обход не запускается"
    sc = (ROOT / "bot" / "handlers" / "seller_check.py").read_text(encoding="utf-8")
    assert "Вечерняя распродажа" in sc, "продавцу негде её включить"
    assert sorted(ROOT.glob("schema_v*_evening_sale.sql")), "таблиц распродажи нет в схеме"


# --- живой Postgres --------------------------------------------------------

@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p):
    await p.execute("DELETE FROM evening_sale_offers WHERE buyer_chat_id = ANY($1::bigint[])",
                    [BUYER, STRANGER])
    await p.execute("DELETE FROM buyer_errands WHERE buyer_chat_id = ANY($1::bigint[])",
                    [BUYER, STRANGER])
    await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM evening_sale_rules WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed(p, *, cap: int = 30):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'bake_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:es-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, discount_max_percent) "
        "VALUES($1,$2,'Пекарня','uah',$3) RETURNING id", OWNER, BOT_ID, int(cap))
    product = await p.fetchval(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, currency) "
        "VALUES($1,$2,'Хлеб бородинский',10000,'UAH') RETURNING id", persona, OWNER)
    await p.execute(
        "INSERT INTO buyer_errands(buyer_chat_id, bot_id, query_text, status) "
        "VALUES($1,$2,'ищу хлеб бородинский','active')", BUYER, BOT_ID)
    return int(persona), int(product)


@pytest.fixture
def sent(monkeypatch):
    box: list = []

    async def _send(session, token, chat_id, text, buttons=None, reply_markup=None,
                    disable_notification=False, **kw):
        box.append({"chat_id": int(chat_id), "text": text})
        return True, None

    from services import bot_api
    monkeypatch.setattr(bot_api, "send_message", _send)
    return box


def _evening():
    return datetime(2026, 12, 26, 21, 0, tzinfo=timezone.utc)


def test_выключенная_распродажа_молчит(pool, sent):
    persona, _ = _run(_seed(pool))
    out = _run(es.sweep(pool, object(), "1:main", now=_evening()))
    assert out["shops"] == 0 and sent == []


def test_без_потолка_владельца_молчим(pool, sent):
    persona, _ = _run(_seed(pool, cap=0))
    _run(es.set_rule(pool, persona, OWNER, enabled=True, from_hour=19))
    out = _run(es.sweep(pool, object(), "1:main", now=_evening()))
    assert out["shops"] == 0 and sent == [], "цену назначает владелец, а не мы"


def test_предложение_уходит_только_просившему(pool, sent):
    persona, product = _run(_seed(pool))
    _run(es.set_rule(pool, persona, OWNER, enabled=True, from_hour=19))
    out = _run(es.sweep(pool, object(), "1:main", now=_evening()))
    assert out["sent"] == 1, f"остаток не дошёл до того, кто его искал: {out}"
    assert [m["chat_id"] for m in sent] == [BUYER]
    assert "Хлеб бородинский" in sent[0]["text"] and "−" in sent[0]["text"]
    status = _run(pool.fetchval(
        "SELECT status FROM buyer_errands WHERE buyer_chat_id=$1", BUYER))
    assert status == "active", "предложение не должно закрывать поручение"


def test_одно_предложение_в_сутки(pool, sent):
    persona, product = _run(_seed(pool))
    _run(es.set_rule(pool, persona, OWNER, enabled=True, from_hour=19))
    _run(es.sweep(pool, object(), "1:main", now=_evening()))
    _run(es.sweep(pool, object(), "1:main", now=_evening()))
    assert len(sent) == 1, "человек получил вечером два письма об одном товаре"


def test_чужому_не_пишем(pool, sent):
    persona, product = _run(_seed(pool))
    _run(pool.execute("DELETE FROM buyer_errands WHERE buyer_chat_id=$1", BUYER))
    _run(pool.execute(
        "INSERT INTO buyer_errands(buyer_chat_id, bot_id, query_text, status) "
        "VALUES($1,$2,'ищу велосипед','active')", STRANGER, BOT_ID))
    _run(es.set_rule(pool, persona, OWNER, enabled=True, from_hour=19))
    out = _run(es.sweep(pool, object(), "1:main", now=_evening()))
    assert out["sent"] == 0 and sent == [], (
        "предложение ушло человеку, который этого не искал")


def test_днём_не_пишем(pool, sent):
    persona, _ = _run(_seed(pool))
    _run(es.set_rule(pool, persona, OWNER, enabled=True, from_hour=19))
    noon = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    out = _run(es.sweep(pool, object(), "1:main", now=noon))
    assert out["sent"] == 0 and sent == []
