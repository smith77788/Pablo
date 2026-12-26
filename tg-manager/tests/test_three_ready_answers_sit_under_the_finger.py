"""Три ответа под пальцем: нажатие отвечает клиенту (изобретение №23).

Оператор пишет одно и то же по двадцать раз на дню. Под уведомлением лежат
три готовых ответа к последней реплике клиента. Границы, которые стерегутся:

  * ответов не больше трёх: длинный список возвращает ту же проблему;
  * цена берётся ИЗ ПРАЙСА; нет совпадения — кнопки с ценой нет вовсе;
  * условия доставки — строки самого владельца; не завёл — кнопки нет;
  * ответ не торгуется: ни скидок, ни сроков, ни обещаний возврата;
  * текст собирается в момент НАЖАТИЯ, а не показа;
  * чужой точкой ответ не отправляется.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import quick_replies as qr

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 7_919_777
OTHER = 7_919_778
BOT_ID = 7_919_900
CLIENT = 7_919_001
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_ответов_не_больше_трёх():
    kinds = qr.kinds_for("сколько стоит, где мой заказ и есть ли доставка?")
    assert len(kinds) <= qr.MAX
    assert "price" in kinds
    assert "wait" in qr.kinds_for("ну здравствуйте"), (
        "хоть один ответ должен быть всегда: «сейчас уточню» подходит к любому")


def test_цена_только_из_прайса():
    persona = {"name": "Пекарня", "currency": "UAH"}
    with_product = qr.body_of("price", product={"name": "Хлеб", "price_cents": 10000},
                              persona=persona)
    assert "100.00 UAH" in with_product
    assert qr.body_of("price", product=None, persona=persona) == "", (
        "без совпадения по прайсу кнопки с ценой быть не должно")


def test_готовый_ответ_не_торгуется():
    persona = {"name": "Пекарня", "currency": "UAH"}
    for kind in ("status", "wait"):
        body = qr.body_of(kind, product=None, persona=persona)
        assert body
        for word in ("скид", "завтра", "в течение", "гарантир", "верну деньги",
                     "возврат"):
            assert word not in body.lower(), f"«{kind}» не обещает: «{word}»"
    assert qr.body_of("delivery", product=None, persona=persona, delivery="") == "", (
        "владелец не завёл доставку — ответа о доставке нет")


def test_кнопка_разбирается_строго():
    assert qr.parse_cb("qr:5:7:price") == (5, 7, "price")
    assert qr.parse_cb("qr:5:-7:wait") == (5, -7, "wait"), "чат группы отрицательный"
    assert qr.parse_cb("qr:5:7:discount") is None, "чужое действие не исполняем"
    assert qr.parse_cb("st:5:7:price") is None
    assert qr.parse_cb("qr:5:7") is None


def test_кнопки_строятся_по_готовым_ответам():
    opts = [{"kind": "price", "label": "💬 Назвать цену", "body": "Хлеб — 100.00 UAH."},
            {"kind": "wait", "label": "⏳ Сейчас уточню", "body": "Принял"}]
    kb = qr.buttons(BOT_ID, CLIENT, opts)
    assert len(kb) == 2 and kb[0]["callback_data"].endswith(":price")
    assert qr.buttons(BOT_ID, CLIENT, []) == [], "нечем ответить — ряда нет вовсе"


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "quick_replies_handler.router" in main
    desk = (ROOT / "services" / "sales_desk.py").read_text(encoding="utf-8")
    assert "quick_replies" in desk, "кнопки не попадают в уведомление"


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
    for owner in (OWNER, OTHER):
        await p.execute("DELETE FROM bot_sales_dialogs WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_delivery WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", owner)
        await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", owner)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed(p, *, with_delivery: bool = True):
    await _clean(p)
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,$3,'qr_bot',TRUE) ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE",
        BOT_ID, OWNER, f"1:qr-test-{BOT_ID}")
    persona = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency, is_active) "
        "VALUES($1,$2,'Пекарня','UAH',TRUE) RETURNING id", OWNER, BOT_ID)
    await p.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, currency,"
        " is_active, in_stock) VALUES($1,$2,'Хлеб бородинский',10000,'UAH',TRUE,TRUE)",
        persona, OWNER)
    if with_delivery:
        await p.execute(
            "INSERT INTO bot_sales_delivery(persona_id, owner_id, name, price_cents, eta,"
            " zones, is_active) VALUES($1,$2,'Курьер',5000,'1-2 дня','Киев',TRUE)",
            persona, OWNER)
    await p.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id,"
        " stage, history, msg_count, handed_off, handed_off_at)"
        " VALUES($1,$2,$3,$4,'consult',$5::jsonb,2,TRUE,now())",
        BOT_ID, CLIENT, OWNER, persona,
        '[{"role": "user", "content": "сколько стоит хлеб бородинский и есть доставка?"}]')
    return int(persona)


def test_три_ответа_собираются_из_данных(pool):
    _run(_seed(pool))
    opts = _run(qr.options(pool, bot_id=BOT_ID, chat_id=CLIENT, owner_id=OWNER))
    kinds = [o["kind"] for o in opts]
    assert len(opts) <= qr.MAX and "price" in kinds and "delivery" in kinds
    price = next(o for o in opts if o["kind"] == "price")
    assert "100.00 UAH" in price["body"]
    delivery = next(o for o in opts if o["kind"] == "delivery")
    assert "Курьер" in delivery["body"] and "1-2 дня" in delivery["body"]
    assert _run(qr.options(pool, bot_id=BOT_ID, chat_id=CLIENT, owner_id=OTHER)) == [], (
        "по чужому диалогу готовых ответов нет")


def test_без_доставки_владельца_кнопки_о_доставке_нет(pool):
    _run(_seed(pool, with_delivery=False))
    opts = _run(qr.options(pool, bot_id=BOT_ID, chat_id=CLIENT, owner_id=OWNER))
    assert "delivery" not in [o["kind"] for o in opts], (
        "условия доставки придумывать нельзя: их задаёт владелец")


def test_нажатие_отправляет_клиенту_и_только_своей_точкой(pool):
    _run(_seed(pool))
    from services import bot_api
    sent: list = []

    async def _send(session, token, chat_id, text, **kw):
        sent.append({"chat_id": int(chat_id), "text": text})
        return True, None

    old = bot_api.send_message
    bot_api.send_message = _send
    try:
        bad = _run(qr.send(pool, None, bot_id=BOT_ID, chat_id=CLIENT,
                           owner_id=OTHER, kind="price"))
        assert bad == "" and sent == [], "чужой точкой клиенту не пишем"
        body = _run(qr.send(pool, None, bot_id=BOT_ID, chat_id=CLIENT,
                            owner_id=OWNER, kind="price"))
        assert "100.00 UAH" in body and sent and sent[0]["chat_id"] == CLIENT
    finally:
        bot_api.send_message = old

    hist = _run(pool.fetchval(
        "SELECT history FROM bot_sales_dialogs WHERE bot_id=$1 AND customer_chat_id=$2",
        BOT_ID, CLIENT))
    import json
    hist = hist if isinstance(hist, list) else json.loads(hist)
    assert any("100.00 UAH" in str(t.get("content") or "") for t in hist), (
        "отправленный ответ обязан попасть в историю диалога")


def test_цена_берётся_в_момент_нажатия(pool):
    _run(_seed(pool))
    _run(pool.execute(
        "UPDATE bot_sales_products SET price_cents=20000 WHERE owner_id=$1", OWNER))
    opts = _run(qr.options(pool, bot_id=BOT_ID, chat_id=CLIENT, owner_id=OWNER))
    price = next(o for o in opts if o["kind"] == "price")
    assert "200.00 UAH" in price["body"], (
        "устаревшую цену отправлять нельзя: текст собирается при нажатии")
