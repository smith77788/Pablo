"""Общий список покупок: пункт живёт в группе и сам находит продавца (изобретение №8).

Бытовые покупки тонули в переписке: «купи молоко» терялось, купленное никто не
вычёркивал, одно и то же брали дважды. Теперь в группе один живой список.

Здесь стерегутся обещания, нарушение которых делает список вредным:

  * бот ведёт ОДНО сообщение-список и правит его на месте, а не плодит новые;
  * обычное сообщение в семейном чате пунктом не становится — только «+ …»;
  * повтор не плодит вторую строку того же пункта;
  * вычеркнуть и вернуть пункт может любой участник: список общий;
  * подбор показывает только продавцов, включивших показ в поиске, и ничего не
    заказывает сам — кнопка ведёт к продавцу.
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services import family_list as fl

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
CHAT = -100_7512_001
USER = 7_512_100
OWNER = 7_512_777
BOT_ID = 7_512_900
ROOT = pathlib.Path(__file__).resolve().parents[1]
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


def test_пунктом_становится_только_явная_запись():
    assert fl.parse_add("+ молоко") == ["молоко"]
    assert fl.parse_add("+ молоко, хлеб") == ["молоко", "хлеб"]
    assert fl.parse_add("/add молоко") == ["молоко"]
    assert fl.parse_add("мама купила молоко") == [], (
        "обычное сообщение семьи не должно падать в список")
    assert fl.parse_add("") == [] and fl.parse_add("+") == []


def test_список_читается_и_считает_остаток():
    items = [{"id": 1, "text": "молоко", "done": False, "matched_shop": "Ферма"},
             {"id": 2, "text": "хлеб", "done": True}]
    text = fl.render("Список покупок", items)
    assert "▫️ молоко" in text and "✅ хлеб" in text
    assert "есть у «Ферма»" in text
    assert "Осталось: 1 из 2" in text
    assert "Список пуст" in fl.render("Список покупок", [])


def test_кнопки_ведут_к_продавцу_и_не_заказывают():
    items = [{"id": 1, "text": "молоко", "done": False, "matched_shop": "Ферма",
              "matched_url": "https://t.me/farm_bot?start=net5"},
             {"id": 2, "text": "хлеб", "done": True}]
    rows = fl.keyboard(items)["inline_keyboard"]
    assert rows[0][0]["callback_data"] == "fl:done:1"
    assert rows[0][1]["url"] == "https://t.me/farm_bot?start=net5", (
        "подбор должен вести к продавцу, а не оформлять заказ")
    assert any(b.get("callback_data") == "fl:clear:0" for row in rows for b in row)
    assert all("url" not in b or b["url"].startswith("https://t.me/")
               for row in rows for b in row)


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "family_list_handler.router" in main, "/list не включён в бота"
    assert '_resilient("family_list"' in main, "подбор продавцов не запускается"
    h = (ROOT / "bot" / "handlers" / "family_list.py").read_text(encoding="utf-8")
    assert "edit_text" in h, "список обязан переписываться на месте, а не плодить сообщения"
    assert sorted(ROOT.glob("schema_v*_family_list.sql")), "таблиц списка нет в схеме"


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
    await p.execute("DELETE FROM family_lists WHERE chat_id=$1", CHAT)
    await p.execute("DELETE FROM bot_sales_products WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM bot_sales_personas WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM seller_public WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM managed_bots WHERE bot_id=$1", BOT_ID)


async def _seed_seller(p, *, in_search: bool):
    await p.execute(
        "INSERT INTO managed_bots(bot_id, added_by, token, username, is_active) "
        "VALUES($1,$2,'1:fl-test','farm_bot',TRUE) "
        "ON CONFLICT (bot_id) DO UPDATE SET is_active=TRUE", BOT_ID, OWNER)
    pid = await p.fetchval(
        "INSERT INTO bot_sales_personas(owner_id, bot_id, name, currency) "
        "VALUES($1,$2,'Ферма','uah') RETURNING id", OWNER, BOT_ID)
    await p.execute(
        "INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents, currency) "
        "VALUES($1,$2,'Молоко домашнее',4500,'UAH')", pid, OWNER)
    await p.execute(
        "INSERT INTO seller_public(owner_id, published, in_search) VALUES($1,TRUE,$2) "
        "ON CONFLICT (owner_id) DO UPDATE SET in_search=$2", OWNER, in_search)


def test_список_один_на_чат_и_повтор_не_плодит_строк(pool):
    _run(_clean(pool))
    a = _run(fl.get_or_create(pool, CHAT, USER))
    b = _run(fl.get_or_create(pool, CHAT, USER + 1))
    assert int(a["id"]) == int(b["id"]), "в чате появился второй список"
    assert _run(fl.add_items(pool, int(a["id"]), ["молоко", "хлеб"], USER)) == 2
    assert _run(fl.add_items(pool, int(a["id"]), ["Молоко"], USER + 1)) == 0
    items = _run(fl.items_of(pool, int(a["id"])))
    assert [i["text"] for i in items] == ["молоко", "хлеб"]


def test_вычеркнуть_может_любой_и_купленное_убирается(pool):
    _run(_clean(pool))
    lst = _run(fl.get_or_create(pool, CHAT, USER))
    _run(fl.add_items(pool, int(lst["id"]), ["молоко", "хлеб"], USER))
    items = _run(fl.items_of(pool, int(lst["id"])))
    assert _run(fl.mark_done(pool, int(lst["id"]), int(items[0]["id"]))) is True
    assert _run(fl.items_of(pool, int(lst["id"])))[0]["done"] is True
    assert _run(fl.mark_done(pool, int(lst["id"]), int(items[0]["id"]))) is True
    assert _run(fl.items_of(pool, int(lst["id"])))[0]["done"] is False, (
        "повторное нажатие должно возвращать пункт: ошиблись — вернули")
    _run(fl.mark_done(pool, int(lst["id"]), int(items[1]["id"])))
    assert _run(fl.clear_done(pool, int(lst["id"]))) == 1
    assert [i["text"] for i in _run(fl.items_of(pool, int(lst["id"])))] == ["молоко"]


def test_чужой_пункт_не_вычеркнуть_через_другой_список(pool):
    _run(_clean(pool))
    lst = _run(fl.get_or_create(pool, CHAT, USER))
    _run(fl.add_items(pool, int(lst["id"]), ["молоко"], USER))
    item = _run(fl.items_of(pool, int(lst["id"])))[0]
    other = _run(fl.get_or_create(pool, CHAT - 1, USER))
    assert _run(fl.mark_done(pool, int(other["id"]), int(item["id"]))) is False
    _run(pool.execute("DELETE FROM family_lists WHERE chat_id=$1", CHAT - 1))


def test_продавец_вне_поиска_не_подставляется(pool):
    _run(_clean(pool))
    _run(_seed_seller(pool, in_search=False))
    lst = _run(fl.get_or_create(pool, CHAT, USER))
    _run(fl.add_items(pool, int(lst["id"]), ["молоко"], USER))
    out = _run(fl.sweep(pool))
    assert out["matched"] == 0
    assert _run(fl.items_of(pool, int(lst["id"])))[0]["matched_url"] is None


def test_пункт_сам_находит_продавца(pool):
    _run(_clean(pool))
    _run(_seed_seller(pool, in_search=True))
    lst = _run(fl.get_or_create(pool, CHAT, USER))
    _run(fl.add_items(pool, int(lst["id"]), ["молоко"], USER))
    out = _run(fl.sweep(pool))
    assert out["matched"] == 1, "товар в сети есть, а пункт остался без продавца"
    item = _run(fl.items_of(pool, int(lst["id"])))[0]
    assert item["matched_shop"] == "Ферма"
    assert item["matched_url"].startswith("https://t.me/farm_bot?start=net")


def test_купленный_пункт_продавца_больше_не_ищет(pool):
    _run(_clean(pool))
    _run(_seed_seller(pool, in_search=True))
    lst = _run(fl.get_or_create(pool, CHAT, USER))
    _run(fl.add_items(pool, int(lst["id"]), ["молоко"], USER))
    item = _run(fl.items_of(pool, int(lst["id"])))[0]
    _run(fl.mark_done(pool, int(lst["id"]), int(item["id"])))
    assert _run(fl.sweep(pool))["checked"] == 0
